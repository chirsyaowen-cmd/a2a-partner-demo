"""两个本机进程，通过 A2A 发送和接收第一条合作邀约。"""
import argparse
import asyncio
import sqlite3
import sys
from contextlib import asynccontextmanager, closing
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import uvicorn
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.client.errors import A2AClientError
from a2a.helpers import get_message_text, new_task_from_user_message, new_text_message
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks.database_task_store import DatabaseTaskStore
from a2a.types import (
    AgentCapabilities, AgentCard, AgentInterface, AgentSkill, ListTasksRequest,
    Role, SendMessageRequest, TaskState,
)
from a2a.utils.errors import InvalidParamsError, TaskNotCancelableError
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.applications import Starlette

from memory_demo import LABELS, ROOT, preferences

SKILL = "receive-partner-invitation"
WAITING = TaskState.TASK_STATE_INPUT_REQUIRED


class CandidateAgent(AgentExecutor):
    async def execute(self, context, event_queue):
        if not context.message or not context.get_user_input().strip():
            raise InvalidParamsError(message="邀约正文不能为空")
        task = new_task_from_user_message(context.message)
        task.status.state = WAITING
        await event_queue.enqueue_event(task)

    async def cancel(self, context, event_queue):
        raise TaskNotCancelableError(message="此步只演示收件")


class InvitationHandler(DefaultRequestHandler):
    """本机单进程收件箱。一个邀约号对应一个 A2A 上下文和一条任务。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.receive_lock = asyncio.Lock()

    async def on_message_send(self, params, context):
        message = params.message
        if message.task_id:
            raise InvalidParamsError(message="此收件箱只接收新邀约或原邀约重发")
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
                return existing
            # 返回收件回执前，先等 SDK 将本次任务写入 SQLite。
            params.configuration.return_immediately = False
            return await super().on_message_send(params, context)


def candidate_app(data, port):
    data.mkdir(parents=True, exist_ok=True)
    engine = create_async_engine(URL.create(
        "sqlite+aiosqlite", database=str(data / "inbox.sqlite")))
    store = DatabaseTaskStore(engine)
    card = AgentCard(
        name="小林的候选方 Agent", description="接收合作邀约，等待小林本人答复", version="0.1.0",
        capabilities=AgentCapabilities(), default_input_modes=["text/plain"], default_output_modes=["text/plain"],
        skills=[AgentSkill(id=SKILL, name="接收合作邀约",
                           description="把邀约存入收件箱", tags=["合作邀约"])],
        supported_interfaces=[AgentInterface(
            protocol_binding="JSONRPC", protocol_version="1.0", url=f"http://127.0.0.1:{port}/a2a",
        )],
    )
    handler = InvitationHandler(
        agent_executor=CandidateAgent(), task_store=store, agent_card=card)

    @asynccontextmanager
    async def lifespan(app):
        await store.initialize()
        try:
            yield
        finally:
            await engine.dispose()

    return Starlette(routes=[
        *create_agent_card_routes(card), *
        create_jsonrpc_routes(handler, rpc_url="/a2a"),
    ], lifespan=lifespan)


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


async def visit_candidate(args):
    if args.command == "send":
        body = invitation_text(args)
    async with httpx.AsyncClient(trust_env=False, timeout=15) as http:
        card = await A2ACardResolver(http, f"http://127.0.0.1:{args.port}").get_agent_card()
        if not any(skill.id == SKILL for skill in card.skills):
            raise ValueError("对方的能力卡未声明可以接收合作邀约。")
        client = await create_client(card, client_config=ClientConfig(httpx_client=http, streaming=False))
        try:
            if args.command == "send":
                invite_id = str(args.invite_id or uuid4())
                print(f"发往{card.name} · 邀约编号 {invite_id}", flush=True)
                message = new_text_message(
                    body, role=Role.ROLE_USER, context_id=invite_id)
                async for event in client.send_message(SendMessageRequest(message=message)):
                    if not event.HasField("task") or event.task.status.state != WAITING:
                        raise ValueError("未获得候选方的待答复回执。")
                    print(f"已送达，等待本人答复 · 任务编号 {event.task.id}")
                return
            request = ListTasksRequest(status=WAITING, history_length=1)
            while True:
                page = await client.list_tasks(request)
                for task in page.tasks:
                    print(
                        f"{task.id}  等待本人答复  {get_message_text(task.history[0])}")
                if not page.next_page_token:
                    if not page.total_size:
                        print("收件箱为空。")
                    return
                request.page_token = page.next_page_token
        finally:
            await client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", type=Path, default=ROOT / ".data")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="启动本机候选方 Agent")
    send = commands.add_parser("send", help="用已确认条件或指定正文发出邀约")
    send.add_argument("text", nargs="?")
    send.add_argument("--user", default="demo")
    send.add_argument("--invite-id", type=UUID, help="用同一个编号重发同一条邀约")
    commands.add_parser("inbox", help="查看小林收到的待答复邀约")
    args = parser.parse_args()
    if args.command == "serve":
        uvicorn.run(candidate_app(args.data, args.port),
                    host="127.0.0.1", port=args.port)
        return 0
    try:
        asyncio.run(visit_candidate(args))
    except (httpx.HTTPError, A2AClientError, ValueError) as exc:
        print(f"操作未完成。请确认候选方已启动。{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
