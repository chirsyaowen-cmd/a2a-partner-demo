"""两个本机进程，通过 A2A 发送和接收第一条合作邀约。"""
import argparse
import json
import asyncio
import os
import sqlite3
import sys
from weakref import WeakValueDictionary
from contextlib import asynccontextmanager, closing
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import uvicorn
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.client.errors import A2AClientError
from a2a.helpers import get_message_text, new_task_from_user_message, new_text_message
from a2a.server.agent_execution import AgentExecutor
from a2a.server.models import TaskModel
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks.database_task_store import DatabaseTaskStore
from a2a.types import (
    AgentCapabilities, AgentCard, AgentInterface, AgentSkill, GetTaskRequest, ListTasksRequest,
    Role, SendMessageRequest, TaskState, TaskStatus,
)
from a2a.utils.errors import InvalidParamsError, TaskNotCancelableError, TaskNotFoundError
from google.protobuf.json_format import MessageToDict
from sqlalchemy import URL, create_engine, select, update
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware

import disclosures
import clarifications
import reception
import screening
import chat_history
from memory_demo import LABELS, ROOT, preferences

SKILL = "receive-partner-invitation"
WAITING = TaskState.TASK_STATE_INPUT_REQUIRED
DECISIONS = {"接受": TaskState.TASK_STATE_COMPLETED,
             "拒绝": TaskState.TASK_STATE_REJECTED}
STATUS_TEXT = {WAITING: "等待答复", **{state: f"已{choice}" for choice, state in DECISIONS.items()}}


def describe_state(state, name):
    if state == WAITING:
        return "等待本人答复"
    return name + STATUS_TEXT[state] if state in STATUS_TEXT else TaskState.Name(state)


@asynccontextmanager
async def peer_client(base_url, token=None, skill=SKILL, *, receipt=None):
    """根据对方公布的能力卡连接同一站点上的 A2A 接口。"""
    async with httpx.AsyncClient(trust_env=False, timeout=15) as http:
        card = await A2ACardResolver(http, base_url).get_agent_card()
        if skill == screening.SKILL and not any(s.id == skill for s in card.skills):
            raise ValueError("对方目前未开放融资初筛。")
        if skill and not any(s.id == skill for s in card.skills):
            raise ValueError("对方的能力卡未声明可以接收合作邀约。")
        expected = base_url.rstrip("/") + "/a2a"
        matches = [i for i in card.supported_interfaces if i.protocol_binding == "JSONRPC" and i.url == expected and i.protocol_version == "1.0"]
        if not matches:
            raise ValueError("对方能力卡中的公开地址与配置不一致。")
        # 只向已配置的对端发送凭据。
        del card.supported_interfaces[:]
        card.supported_interfaces.add().CopyFrom(matches[0])
        if token:
            http.headers["Authorization"] = f"Bearer {token}"
        if receipt:
            http.headers["X-Invitation-Receipt"] = receipt
        client = await create_client(card, client_config=ClientConfig(httpx_client=http, streaming=False))
        try:
            yield card, client
        finally:
            await client.close()


async def deliver(client, body, invite_id, sender=None, *, recipient_scope=None, funding=False):
    message = new_text_message(body, role=Role.ROLE_USER, context_id=invite_id)
    if sender:
        message.metadata.update({"sender": sender})
    if recipient_scope:
        message.metadata.update({"recipient_scope": recipient_scope})
    if funding:
        message.metadata.update({"funding_screening": True})
    async for event in client.send_message(SendMessageRequest(message=message)):
        if event.HasField("task") and event.task.status.state in STATUS_TEXT:
            return event.task
    raise ValueError("未获得有效的邀约回执。")



class CandidateAgent(AgentExecutor):
    async def execute(self, context, event_queue):
        if not context.message or not context.get_user_input().strip():
            raise InvalidParamsError(message="邀约正文不能为空")
        task = new_task_from_user_message(context.message)
        task.status.state = WAITING
        await event_queue.enqueue_event(task)

    async def cancel(self, context, event_queue):
        raise TaskNotCancelableError(message="暂不支持撤回邀约")


class InvitationHandler(DefaultRequestHandler):
    """本机单进程收件箱。一个邀约号对应一个 A2A 上下文和一条任务。"""

    def __init__(self, data, name, screening_enabled=False, **kwargs):
        super().__init__(**kwargs)
        self.screening_enabled = screening_enabled
        self.discovery = None
        self.data = data
        self.name = name
        self.turn_locks = WeakValueDictionary()
        self.receive_lock = asyncio.Lock()

    def check_invitation(self, task_id, *, bind=False):
        try:
            with clarifications.database(self.data) as db:
                disclosures.check_receipt(db,"invitation",task_id,disclosures.incoming_receipt.get(),bind=bind)
        except ValueError as exc:
            raise InvalidParamsError(message=str(exc)) from exc

    async def on_get_task(self, params, context):
        task = await super().on_get_task(params, context)
        task.metadata.update({"messages": chat_history.messages(self.data, task.id),
                              "clarifications": clarifications.thread(self.data, task.id),
                              "reception": reception.turns(self.data, task.id)})
        if self.screening_enabled and task.status.state == WAITING:
            with clarifications.database(self.data) as db:
                review = reception.assessment(db, task.id)
            if review and review["status"] == "ask":
                task.metadata.update({"screening_question": review["reason"]})
        self.check_invitation(params.id)
        return task

    async def on_message_send(self, params, context):
        message = params.message
        if dict(message.metadata).get("kind") == "continuous-discovery":
            if self.discovery is None or message.task_id or message.role != Role.ROLE_USER:
                raise InvalidParamsError(message="此工作台尚未开启持续发现。")
            try:
                payload = json.loads(get_message_text(message))
                if not isinstance(payload, dict):
                    raise ValueError("自动追问格式有误。")
                result = await self.discovery.receive(payload)
            except (ValueError, TypeError, PermissionError) as exc:
                raise InvalidParamsError(message=str(exc)) from exc
            return new_text_message(json.dumps(result, ensure_ascii=False), role=Role.ROLE_AGENT,
                                    context_id=message.context_id)
        if dict(message.metadata).get("kind") == screening.SKILL:
            if not self.screening_enabled or message.task_id or message.role != Role.ROLE_USER:
                raise InvalidParamsError(message="此请求不支持融资初筛。")
            try:
                payload = json.loads(get_message_text(message))
                if not isinstance(payload, dict):
                    raise ValueError("项目摘要格式有误。")
                result = await asyncio.to_thread(screening.evaluate, self.data, payload,
                                                 message.context_id or message.message_id, message.message_id)
            except ValueError as exc:
                raise InvalidParamsError(message=str(exc)) from exc
            return new_text_message(json.dumps(result, ensure_ascii=False), role=Role.ROLE_AGENT,
                                    context_id=message.context_id)
        if message.task_id:
            task = await self.task_store.get(message.task_id, context)
            if task is None:
                raise TaskNotFoundError()
            kind = dict(message.metadata).get("kind")
            if message.context_id != task.context_id or message.role != Role.ROLE_USER or kind not in ("question","chat"):
                raise InvalidParamsError(message="请在原邀约下提交消息。")
            self.check_invitation(task.id, bind=True)
            try:
                if kind == "chat":
                    if task.status.state != WAITING:
                        raise ValueError("这封邀约已经由本人决定。")
                    async with self.turn_locks.setdefault(task.id, asyncio.Lock()):
                        await asyncio.to_thread(reception.receive, self.data, task.id, message.message_id,
                                                get_message_text(message), self.name, dict(message.metadata).get("reply_to"),
                                                funding=self.screening_enabled,
                                                speaker="sender_agent" if dict(message.metadata).get("agent_answer") is True else "sender")
                else:
                    await asyncio.to_thread(clarifications.record_question, self.data, task.id,
                                            message.message_id, get_message_text(message))
            except ValueError as exc:
                raise InvalidParamsError(message=str(exc)) from exc
            return await self.on_get_task(GetTaskRequest(id=task.id), context)
        message.context_id = message.context_id or message.message_id
        async with self.receive_lock:
            page = await self.task_store.list(
                ListTasksRequest(context_id=message.context_id,
                                 page_size=1, history_length=1), context
            )
            if page.tasks:
                existing = page.tasks[0]
                if get_message_text(existing.history[0]) != get_message_text(message):
                    raise InvalidParamsError(message="该邀约编号已经用于其他正文")
                if dict(existing.history[0].metadata).get("sender") != dict(message.metadata).get("sender"):
                    raise InvalidParamsError(message="同一邀约编号不能更换发件人。")
                if dict(existing.history[0].metadata).get("recipient_scope") != dict(message.metadata).get("recipient_scope"):
                    raise InvalidParamsError(message="同一邀约编号不能更换所属项目。")
                task = existing
            else:
                params.configuration.return_immediately = False
                task = await super().on_message_send(params, context)
            self.check_invitation(task.id, bind=True)
        if task.status.state == WAITING:
            scope = dict(task.history[0].metadata).get("recipient_scope")
            if scope and not page.tasks:
                import knowledge
                try:
                    knowledge.bind_task(self.data, task.id, scope)
                except ValueError as exc:
                    raise InvalidParamsError(message=str(exc)) from exc
            async with self.turn_locks.setdefault(task.id, asyncio.Lock()):
                await asyncio.to_thread(reception.receive, self.data, task.id, "opening",
                                        get_message_text(message), self.name,
                                        funding=self.screening_enabled and dict(task.history[0].metadata).get("funding_screening") is True)
        return await self.on_get_task(GetTaskRequest(id=task.id), context)


def candidate_app(data, port, *, name="小林", public_url=None, screening_enabled=False):
    public_url = (public_url or f"http://127.0.0.1:{port}").rstrip("/")
    data.mkdir(parents=True, exist_ok=True)
    clarifications.initialize(data)
    reception.initialize(data)
    chat_history.initialize(data)
    engine = create_async_engine(URL.create(
        "sqlite+aiosqlite", database=str(data / "inbox.sqlite")))
    store = DatabaseTaskStore(engine)
    card = AgentCard(
        name=f"{name}的 Agent", description=f"接收合作邀约，等待{name}本人答复", version="0.1.0",
        capabilities=AgentCapabilities(), default_input_modes=["text/plain"], default_output_modes=["text/plain"],
        skills=[AgentSkill(id=SKILL, name="接收合作邀约",
                           description="把邀约存入收件箱", tags=["合作邀约"])],
        supported_interfaces=[AgentInterface(
            protocol_binding="JSONRPC", protocol_version="1.0", url=f"{public_url}/a2a",
        )],
    )
    handler = InvitationHandler(
        data=data, name=name, screening_enabled=screening_enabled, agent_executor=CandidateAgent(), task_store=store, agent_card=card)

    @asynccontextmanager
    async def lifespan(app):
        await store.initialize()
        try:
            yield
        finally:
            await handler.aclose()
            await engine.dispose()

    async def public_card(base):
        has_screening = screening_enabled and screening.preference(data)
        has_discovery = handler.discovery is not None and bool(handler.discovery.config.directory_url)
        if not has_screening and not has_discovery:
            return base
        advertised = AgentCard()
        advertised.CopyFrom(base)
        if has_screening:
            advertised.skills.add(id=screening.SKILL, name="融资初筛", description="根据当前委托核对项目摘要，可追问一次",
                                  tags=["融资初筛"])
        if has_discovery:
            advertised.skills.add(id="continuous-discovery", name="持续发现与自动追问",
                                  description="按项目核对资料，必要时询问本人并返回答复", tags=["持续发现"])
        return advertised

    app = Starlette(routes=[
        *create_agent_card_routes(card, card_modifier=public_card), *
        create_jsonrpc_routes(handler, rpc_url="/a2a"),
    ], lifespan=lifespan)
    async def invitation_receipt(request, call_next):
        token = disclosures.incoming_receipt.set(request.headers.get("x-invitation-receipt", ""))
        try:
            return await call_next(request)
        finally:
            disclosures.incoming_receipt.reset(token)

    app.add_middleware(BaseHTTPMiddleware, dispatch=invitation_receipt)
    app.state.task_store = store
    app.state.invitation_handler = handler
    return app


def invitation_text(args):
    if args.text is not None:
        if not args.text.strip():
            raise ValueError("请填写邀约正文。")
        return args.text.strip()
    path = args.data / "preferences.sqlite"
    if path.is_file():
        with closing(sqlite3.connect(path)) as db:
            current = preferences(db, args.user)
        if current:
            conditions = "，".join(
                f"{label}：{current[k]}" for k, label in LABELS.items() if k in current)
            return f"你好，我正在找合伙人。我的条件是{conditions}。愿意聊聊吗？"
    raise ValueError("还没有保存条件。请提供邀约正文，或先用 memory_demo.py remember 保存条件。")


def reply_locally(data, task_id, choice, name="小林"):
    """候选人在自己的机器上答复。两次答复同时到达时，只有第一次能改变待答复状态。"""
    path = data / "inbox.sqlite"
    if not path.is_file():
        raise ValueError("此目录没有候选方收件箱。")
    status = TaskStatus(state=DECISIONS[choice])
    status.timestamp.GetCurrentTime()
    state_column = TaskModel.status["state"].as_string()
    engine = create_engine(URL.create("sqlite", database=str(path)))
    try:
        with engine.begin() as connection:
            changed = connection.execute(
                update(TaskModel)
                .where(TaskModel.id == task_id, state_column == TaskState.Name(WAITING))
                .values(status=MessageToDict(status), last_updated=status.timestamp.ToDatetime())
            )
            if not changed.rowcount:
                stored = connection.scalar(
                    select(state_column).where(TaskModel.id == task_id))
                if stored is None:
                    raise ValueError("收件箱中没有这个任务编号，请从 inbox 复制编号。")
                if stored != TaskState.Name(status.state):
                    previous = describe_state(TaskState.Value(stored), name)
                    raise ValueError(f"这条邀约已有结果：{previous}。")
    finally:
        engine.dispose()
    return describe_state(status.state, name)


async def visit_candidate(args):
    if args.command == "send":
        body = invitation_text(args)
    async with peer_client(args.url or f"http://127.0.0.1:{args.port}", os.getenv("PARTNER_LINK_TOKEN")) as (card, client):
        if args.command == "send":
            invite_id = str(args.invite_id or uuid4())
            print(f"发往{card.name} · 邀约编号 {invite_id}", flush=True)
            task = await deliver(client, body, invite_id)
            print(f"已送达，{STATUS_TEXT[task.status.state]} · 任务编号 {task.id}")
            for turn in task.metadata["reception"] if "reception" in task.metadata else []:
                if turn["id"] == "opening":
                    label = "送达状态" if turn["kind"] == "unavailable" else card.name
                    print(f"{label}：{turn['text']}")
            return
        if args.command == "status":
            task = await client.get_task(GetTaskRequest(id=str(args.task_id)))
            print(f"{task.id}  {STATUS_TEXT.get(task.status.state, TaskState.Name(task.status.state))}")
            return
        request = ListTasksRequest(status=WAITING, history_length=1)
        while True:
            page = await client.list_tasks(request)
            for task in page.tasks:
                print(f"{task.id}  等待本人答复  {get_message_text(task.history[0])}")
            if not page.next_page_token:
                if not page.total_size:
                    print("收件箱为空。")
                return
            request.page_token = page.next_page_token


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", type=Path, default=ROOT / ".data")
    parser.add_argument("--url", help="远端实例的公开地址")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="启动本机候选方 Agent")
    send = commands.add_parser("send", help="用已确认条件或指定正文发出邀约")
    send.add_argument("text", nargs="?")
    send.add_argument("--user", default="demo")
    send.add_argument("--invite-id", type=UUID, help="用同一个编号重发同一条邀约")
    commands.add_parser("inbox", help="查看小林收到的待答复邀约")
    reply = commands.add_parser("reply", help="小林在本机答复一条收到的邀约")
    reply.add_argument("task_id", type=UUID)
    reply.add_argument("choice", choices=DECISIONS)
    status = commands.add_parser("status", help="发起方凭任务编号查询结果")
    status.add_argument("task_id", type=UUID)
    args = parser.parse_args()
    if args.command == "serve":
        uvicorn.run(candidate_app(args.data, args.port),
                    host="127.0.0.1", port=args.port)
        return 0
    try:
        if args.command == "reply":
            print(reply_locally(args.data, str(args.task_id), args.choice))
        else:
            asyncio.run(visit_candidate(args))
    except (httpx.HTTPError, A2AClientError, ValueError) as exc:
        print(f"操作未完成。{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
