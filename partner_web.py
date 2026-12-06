"""每位参与者独立运行一份 Web 工作台和 A2A 端点。"""
import argparse
import asyncio
import base64
import binascii
import os
import secrets
import sqlite3
from contextlib import asynccontextmanager, closing, suppress
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4, uuid5
from weakref import WeakValueDictionary

import httpx
import uvicorn
from a2a.client.errors import A2AClientError
from a2a.utils.errors import A2AError, InvalidParamsError, TaskNotFoundError
from a2a.server.context import ServerCallContext
from a2a.types import GetTaskRequest, ListTasksRequest, Role, SendMessageRequest
from a2a.helpers import get_message_text, new_text_message
from google.protobuf.json_format import MessageToDict

import screening
import investor_search
import financing_demo_api
import business_plan
import project_introduction
import project_research
import clarifications
import projects
import reception
import chat_history
import discovery
import discovery_store
import disclosures
import customer_evidence
import knowledge
import model_usage
import venue
import desk_handoff
import desk_cohort
import preference_voice
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.datastructures import URL
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Route, WebSocketRoute
from starlette.staticfiles import StaticFiles

from invitation_demo import STATUS_TEXT, WAITING, candidate_app, deliver, peer_client, reply_locally
from memory_demo import LABELS, ROOT, preferences


PARTICIPANT_ROLES = ("investor", "founder")
RESEARCH_DESK_CHAT = "/assets/venue/chat.html?desk=3&mode=research"


@dataclass(frozen=True)
class Instance:
    name: str
    peer_name: str
    public_url: str
    peer_url: str
    data: Path
    password: str = ""
    token: str = ""
    investor_endpoints: dict[str, str] = field(default_factory=dict)
    directory_url: str = ""
    discovery_interval: float = 60
    daily_token_budget: int = 20000


def origin(value):
    parts = urlsplit(value)
    if (parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None
            or parts.path not in ("", "/") or parts.query or parts.fragment):
        raise ValueError("公开地址必须是完整的 HTTP(S) 站点地址。")
    return value.rstrip("/")


def meeting_agenda(room):
    """两端从同一封邀约已送达的发言整理议程，只引用邀请和提问。"""
    question_events = {f"question:{q['id']}" for q in room["questions"]
                       if q["author"] in ("agent", "owner", "handoff", "needs_information")
                       and q["answer"] != disclosures.DECLINED}
    question_events.update(f"turn:{t['id']}:agent" for t in room["reception"] if t["kind"] == "ask")
    question = ""
    for message in reversed(room["messages"]):
        if message["event"] in question_events and not disclosures.asks_identity(message["text"]):
            question = message["text"]
            break
    return [
        {"minutes": 5, "topic": "各自说说希望这次见面解决什么问题。", "quote": room["body"]},
        {"minutes": 15, "topic": ("结合之前的讨论，说说这个问题怎样影响双方合作。" if question else
                                "各举一个具体例子，讨论能给对方什么帮助、还需要哪些条件。"), "quote": question},
        {"minutes": 5, "topic": "决定是否继续。如果继续，约定下一步由谁做、何时给答复。"},
    ]


def workspace(config, port):
    app = candidate_app(config.data, port, name=config.name, public_url=config.public_url, screening_enabled=True)
    store = app.state.task_store
    outbox = config.data / "outbox.sqlite"
    profile = config.data / "profile.sqlite"
    with closing(sqlite3.connect(profile)) as db, db:
        project_research.initialize(db)
        desk_handoff.initialize(db)
        desk_cohort.initialize(db)
        db.execute("""CREATE TABLE IF NOT EXISTS investor_memory (
            id INTEGER PRIMARY KEY CHECK (id = 1), preference TEXT NOT NULL
        )""")

        if "screening_enabled" not in {r[1] for r in db.execute("PRAGMA table_info(investor_memory)")}:
            db.execute("ALTER TABLE investor_memory ADD COLUMN screening_enabled INTEGER NOT NULL DEFAULT 0")

    with closing(sqlite3.connect(outbox)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS sent (
            id TEXT PRIMARY KEY, peer_url TEXT NOT NULL, peer_name TEXT NOT NULL,
            body TEXT NOT NULL, task_id TEXT, state INTEGER
        )""")

        if "investor_id" not in {row[1] for row in db.execute("PRAGMA table_info(sent)")}:
            db.execute("ALTER TABLE sent ADD COLUMN investor_id TEXT")
        columns = {row[1] for row in db.execute("PRAGMA table_info(sent)")}
        for column in ("discovery_match_id", "owner_scope", "recipient_scope"):
            if column not in columns:
                db.execute(f"ALTER TABLE sent ADD COLUMN {column} TEXT")
        if "funding_screening" not in columns:
            db.execute("ALTER TABLE sent ADD COLUMN funding_screening INTEGER NOT NULL DEFAULT 0")
        if "processed_screening_question" not in columns:
            db.execute("ALTER TABLE sent ADD COLUMN processed_screening_question TEXT")

        db.execute("""CREATE TABLE IF NOT EXISTS sent_questions (
            invite TEXT NOT NULL, id TEXT NOT NULL, question TEXT NOT NULL,
            answer TEXT, author TEXT NOT NULL DEFAULT 'unconfirmed', PRIMARY KEY(invite,id)
        )""")

        db.execute("""CREATE TABLE IF NOT EXISTS sent_turns (
            invite TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, reply_to TEXT,
            kind TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', PRIMARY KEY(invite,id)
        )""")

        db.execute("""CREATE TABLE IF NOT EXISTS sent_chat (
            invite TEXT NOT NULL, seq INTEGER NOT NULL, event TEXT NOT NULL, speaker TEXT NOT NULL,
            text TEXT NOT NULL, at TEXT, PRIMARY KEY(invite,seq)
        )""")

    knowledge.initialize(config.data)
    service = discovery.Discovery(config)
    app.state.discovery = service
    app.state.invitation_handler.discovery = service
    screening_locks = WeakValueDictionary()
    research_locks = WeakValueDictionary()
    research_progress = {}
    desk_wake = asyncio.Event()
    cohort_wake = asyncio.Event()
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with original_lifespan(application):
            worker = asyncio.create_task(service.run())
            desk_worker = asyncio.create_task(desk_handoff.work(config.data, desk_wake))
            cohort_worker = asyncio.create_task(desk_cohort.work(config.data, cohort_wake))
            try:
                yield
            finally:
                worker.cancel()
                desk_worker.cancel()
                cohort_worker.cancel()
                with suppress(asyncio.CancelledError):
                    await cohort_worker
                with suppress(asyncio.CancelledError):
                    await desk_worker
                with suppress(asyncio.CancelledError):
                    await worker

    app.router.lifespan_context = lifespan

    def owner_access(headers):
        if not config.password:
            return True
        auth = headers.get("authorization", "")
        try:
            login = base64.b64decode(auth[6:], validate=True) if auth.startswith("Basic ") else b""
        except (ValueError, binascii.Error):
            return False
        return secrets.compare_digest(login, f"owner:{config.password}".encode())

    async def check_access(request, call_next):
        path = request.url.path
        if path == "/a2a":
            if config.token and not secrets.compare_digest(
                request.headers.get("authorization", "").encode(), f"Bearer {config.token}".encode()
            ):
                return PlainTextResponse("需要对端凭据", 401)
        elif path != "/.well-known/agent-card.json":
            if not owner_access(request.headers):
                return PlainTextResponse("请使用此工作台的账户登录", 401,
                                         headers={"WWW-Authenticate": 'Basic realm="Partner workspace"'})
            if request.method == "POST" and request.headers.get("x-workspace-action") != "1":
                return PlainTextResponse("请从本工作台发起操作", 403)
        with model_usage.context(config.data, "工作台", daily_budget=None):
            try:
                response = await call_next(request)
            except model_usage.BudgetExceeded as exc:
                return JSONResponse({"error": str(exc)}, 429)
        if path.startswith("/assets/venue/") and path.endswith((".html", ".js", ".css")):
            response.headers["Cache-Control"] = "no-cache"
        if (request.method == "POST" and response.status_code < 400
                and path != "/workspace/desk-observe" and not path.startswith("/mcp-demo/")):
            service.wake()
        return response

    async def home(request):
        return FileResponse(ROOT / "web/venue/index.html")

    async def preference_page(request):
        return FileResponse(ROOT / "web/venue/preferences.html")

    async def preference_context(request):
        with discovery_store.database(config.data) as db:
            db.execute("BEGIN")
            role = db.execute("SELECT participant_role FROM profile WHERE id=1").fetchone()
            target = dict(scope=None, label="此浏览器的偏好草稿", preference=None)
            if role and role[0] == "investor":
                row = db.execute("SELECT preference,screening_enabled FROM investor_memory WHERE id=1").fetchone()
                target = dict(scope="investor", label="工作台的投资偏好", preference=row[0] if row else None,
                              screening_enabled=bool(row and row[1]))
            elif role and role[0] == "founder":
                project = db.execute("""SELECT p.project_id,n.name FROM projects p
                                        JOIN project_names n ON n.id=p.project_id WHERE p.active=1""").fetchone()
                if project:
                    scope = "project:" + project[0]
                    row = db.execute("SELECT criteria FROM discovery_settings WHERE scope=?", (scope,)).fetchone()
                    target = dict(scope=scope, label=f"「{project[1]}」的私有筛选需求", preference=row[0] if row else "")
        return JSONResponse(dict(**target, live=bool(preference_voice.auth_headers()), role=role[0] if role else None),
                            headers={"Cache-Control": "no-store"})

    async def preference_call(socket):
        allowed = {config.public_url, f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}"}
        if not owner_access(socket.headers) or socket.headers.get("origin") not in allowed:
            return await socket.close(code=1008)
        with discovery_store.database(config.data) as db:
            role = db.execute("SELECT participant_role FROM profile WHERE id=1").fetchone()
        await preference_voice.serve(socket, founder=bool(role and role[0] == "founder"))

    async def start_first_desk(request):
        return RedirectResponse(f"/assets/venue/chat.html?desk=1&mode=handoff&run={uuid4()}",
                                headers={"Cache-Control": "no-store"})

    async def second_desk(request):
        target = request.url.replace(path="/assets/venue/desk-two.html")
        if not request.query_params.get("session"):
            target = target.replace_query_params(entry=str(uuid4()))
        return RedirectResponse(str(target), headers={"Cache-Control": "no-store"})

    async def cohort_session(request):
        owner = desk_cohort.owner_key(request.cookies.get("desk_two_owner"))
        try:
            with discovery_store.database(config.data) as db:
                db.execute("BEGIN")
                result = desk_cohort.snapshot(db, request.query_params.get("id"), owner)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    async def open_research_desk(request):
        destination = str(URL(RESEARCH_DESK_CHAT + "#table").include_query_params(run=str(uuid4())))
        if config.investor_endpoints:
            with closing(sqlite3.connect(profile)) as db:
                role = db.execute("SELECT participant_role FROM profile WHERE id=1").fetchone()
            if role != ("investor",):
                investor_url = next(iter(config.investor_endpoints.values()))
                destination = investor_url + destination
        return RedirectResponse(destination, headers={"Cache-Control": "no-store"})

    async def workbench_page(request):
        if (request.query_params.get("research") == project_research.DEMO_CONTEXT or
                request.query_params.get("room") == "agent/research/" + project_research.DEMO_CONTEXT):
            return RedirectResponse(RESEARCH_DESK_CHAT + "#private")
        return FileResponse(ROOT / "web/index.html")

    async def venue_snapshot(request):
        rooms = await asyncio.to_thread(venue.conversations, config)
        first_desk = dict(unread=True, project=desk_handoff.PROJECT, founder=desk_handoff.FOUNDER)
        return JSONResponse({"rooms": rooms, "first_desk": first_desk}, headers={"Cache-Control": "no-store"})

    async def research_status(request):
        with discovery_store.database(config.data) as db:
            try:
                project_research.investor(db)
            except PermissionError as exc:
                return JSONResponse({"error": str(exc)}, 403)
        key = (request.query_params.get("project"), request.query_params.get("id"))
        return JSONResponse({"calls": research_progress.get(key, {}).get("calls", [])},
                            headers={"Cache-Control": "no-store"})

    async def desk_session(request):
        key = request.query_params.get("session", desk_handoff.PARENT)
        try:
            result = await asyncio.to_thread(desk_handoff.session, config.data, key)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 404)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    async def snapshot(request):
        query = ListTasksRequest(history_length=1, page_size=100)
        inbox = []
        while True:
            page = await store.list(query, ServerCallContext())
            for task in page.tasks:
                if task.history:
                    msg = task.history[0]
                    inbox.append(dict(id=task.id, body=get_message_text(msg),
                                      person=dict(msg.metadata).get("sender", config.peer_name),
                                      state=STATUS_TEXT.get(task.status.state, "处理中"),
                                      questions=clarifications.thread(config.data, task.id, owner_view=True),
                                      reception=reception.turns(config.data, task.id),
                                      messages=chat_history.messages(config.data, task.id)))
            if not page.next_page_token:
                break
            query.page_token = page.next_page_token
        with clarifications.database(config.data) as db:
            db.execute("BEGIN")
            catalog = projects.catalog(db)
            assignments = dict(db.execute("SELECT task,project_id FROM invitation_projects"))
            for item in inbox:
                item["screening"] = reception.assessment(db, item["id"])
        for item in inbox:
            item["project_id"] = assignments.get(item["id"])
        with clarifications.database(config.data) as db:
            db.execute("ATTACH DATABASE ? AS outgoing", (str(outbox),))
            cards = disclosures.owner_cards(db, inbox)
        with closing(sqlite3.connect(outbox)) as db:
            db.row_factory = sqlite3.Row
            sent = [dict(id=r["id"], body=r["body"], person=r["peer_name"],
                         state=STATUS_TEXT.get(r["state"], "待投递"), task=r["task_id"])
                    for r in db.execute("SELECT * FROM sent ORDER BY rowid DESC")]
            for item in sent:
                item["questions"] = [dict(q) for q in db.execute(
                    "SELECT id,question,answer,author FROM sent_questions WHERE invite=? ORDER BY rowid", (item["id"],))]
                item["reception"] = [dict(r) for r in db.execute(
                    "SELECT id,body,kind,text,reply_to FROM sent_turns WHERE invite=? ORDER BY rowid", (item["id"],))]
                item["messages"] = [dict(r) for r in db.execute(
                    "SELECT seq,event,speaker,text,at FROM sent_chat WHERE invite=? ORDER BY seq", (item["id"],))]
        for item in inbox + sent:
            if item["state"] == "已接受":
                item["agenda"] = meeting_agenda(item)
        saved = {}
        pref_path = config.data / "preferences.sqlite"
        if pref_path.is_file():
            with closing(sqlite3.connect(pref_path)) as db:
                saved = preferences(db, "demo")
        with closing(sqlite3.connect(profile)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("""SELECT participant_role, investor_memory.preference, screening_enabled, filename, pages FROM profile
                LEFT JOIN investor_memory ON investor_memory.id = profile.id AND participant_role = 'investor'
                LEFT JOIN projects ON active = 1 AND participant_role = 'founder'
                WHERE profile.id = 1""").fetchone()
            introductions = project_introduction.projects(db) if row and row["participant_role"] == "founder" else []
            for project in introductions:
                project["pilot_sharing"] = disclosures.pilot_settings(db,project["project_id"])
            recommendations = discovery_store.owner_threads(db, row["participant_role"] if row else None)
            research = project_research.threads(db) if row and row["participant_role"] == "investor" else []
        return JSONResponse(dict(name=config.name, peer=config.peer_name, sent=sent, inbox=inbox,
                                 participant_role=row["participant_role"] if row else None, projects=introductions, assignment_projects=catalog,
                                 investor_options=investor_search.OPTIONS if row and row["participant_role"] == "founder" else {},
                                 screening_enabled=bool(row and row["screening_enabled"]),
                                 investor_preference=row["preference"] if row else None,
                                 discovery_ready=bool(config.directory_url), recommendations=recommendations, disclosure_cards=cards,
                                 research_threads=research,
                                 bp=dict(filename=row["filename"], pages=row["pages"]) if row and row["filename"] else None,
                                 conditions="，".join(f"{LABELS[k]}：{saved[k]}" for k in LABELS if k in saved)))

    async def shortlist_snapshot(request):
        try:
            return JSONResponse(await asyncio.to_thread(service.shortlist, request.query_params.get("scope")))
        except PermissionError as exc:
            return JSONResponse({"error": str(exc)}, 403)
        except (ValueError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, 400)

    async def discovery_snapshot(request):
        return JSONResponse(await asyncio.to_thread(service.snapshot))

    async def memories_snapshot(request):
        return JSONResponse({"memories": await asyncio.to_thread(knowledge.all_memories, config.data),
                             "mandates": await asyncio.to_thread(service.intake_memories)})

    bp_upload_slot = asyncio.Semaphore(1)

    async def upload_bp(request):
        async with bp_upload_slot:
            result = await business_plan.upload(request, profile)
            if isinstance(result, JSONResponse):
                return result
            project_id, revision, bp = result
            try:
                await asyncio.to_thread(project_introduction.change, profile, project_id, "generate",
                                        {"revision": revision})
            except (ValueError, PermissionError):
                # 私有材料已保存。工作台可从当前版本重试生成。
                pass
            return JSONResponse(bp, headers={"X-Project-Id": project_id})

    async def discover(person):
        if not person["reachable"]:
            return
        try:
            async with asyncio.timeout(3), peer_client(config.investor_endpoints[person["id"]], skill=None) as (card, _):
                person["can_screen"] = any(skill.id == screening.SKILL for skill in card.skills)
        except (TimeoutError, ValueError, A2AError, httpx.HTTPError):
            person["card_unavailable"] = True

    async def send_turn(client, invite, task_id, qid, text, metadata):
        msg = new_text_message(text, context_id=invite, task_id=task_id, role=Role.ROLE_USER)
        msg.message_id = qid
        msg.metadata.update(metadata)
        async for event in client.send_message(SendMessageRequest(message=msg)):
            if event.HasField("task") and event.task.id == task_id and event.task.context_id == invite:
                return event.task
        raise ValueError("还未取得消息回执，请重试。")

    async def answer_screening(client, invite, task, body, scope):
        question = dict(task.metadata).get("screening_question")
        if not question or task.status.state != WAITING or task.context_id != invite:
            return task
        question = clarifications.clean(question)
        async with screening_locks.setdefault(invite, asyncio.Lock()):
            with closing(sqlite3.connect(outbox)) as db:
                row = db.execute("SELECT processed_screening_question FROM sent WHERE id=?", (invite,)).fetchone()
            if row[0] == question:
                return task
            with clarifications.database(config.data) as db:
                card = db.execute("""SELECT question,reply FROM disclosure_requests
                                     WHERE channel='screening' AND conversation=? AND message=?""",
                                  (invite, task.id)).fetchone()
            if card:
                if card["question"] != question or not card["reply"]:
                    return task
                answer = card["reply"]
            else:
                answer = await asyncio.to_thread(clarifications.founder_screening_answer, config.data,
                                                 invite, scope, body, question)
                if answer and (answer == disclosures.CONSENT_ACTION or
                        await asyncio.to_thread(disclosures.cleared_reply, config.data, question, answer) != answer):
                    with clarifications.database(config.data) as db:
                        disclosures.request(db, "screening", invite, task.id, question,
                                            proposed_reply=None if answer == disclosures.CONSENT_ACTION else answer)
                    return task
            if answer:
                qid = str(uuid5(UUID(task.id), "screening:opening"))
                try:
                    task = await send_turn(client, invite, task.id, qid, answer,
                                           {"kind":"chat", "reply_to":"opening", "agent_answer":True})
                except (A2AError, A2AClientError, httpx.HTTPError):
                    # 初次送达已成功；保留回执，下次同步原任务时再核对或重试答复。
                    return task
            with closing(sqlite3.connect(outbox)) as db, db:
                db.execute("UPDATE sent SET processed_screening_question=? WHERE id=?", (question,invite))
            return task

    async def action(request):
        op = request.path_params["op"]
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("请求格式有误。")
            if op in ("cohort-open", "cohort-decide", "cohort-retry", "cohort-send", "cohort-next"):
                cookie = request.cookies.get("desk_two_owner")
                new_owner = op == "cohort-open" and not cookie
                if new_owner:
                    cookie = secrets.token_urlsafe(32)
                result = await asyncio.to_thread(desk_cohort.action, config.data, op, payload, desk_cohort.owner_key(cookie))
                if op in ("cohort-decide", "cohort-send", "cohort-retry"):
                    cohort_wake.set()
                response = JSONResponse(result, headers={"Cache-Control": "no-store"})
                if new_owner:
                    response.set_cookie("desk_two_owner", cookie, httponly=True, samesite="strict",
                                        secure=request.url.scheme == "https", path="/workspace", max_age=31536000)
                return response
            if op in ("desk-open", "desk-handoff", "desk-send", "desk-retry", "desk-read", "desk-observe"):
                if op == "desk-open":
                    result = await asyncio.to_thread(desk_handoff.open_room, config.data,
                                                     payload.get("session", payload.get("id", desk_handoff.PARENT)),
                                                     table="session" in payload, watching=payload.get("watch") is True)
                elif op == "desk-observe":
                    result = await asyncio.to_thread(desk_handoff.observe, config.data,
                                                     clarifications.clean(payload.get("id")), payload.get("shown"))
                elif op == "desk-read":
                    result = await asyncio.to_thread(desk_handoff.read_notice, config.data,
                                                     clarifications.clean(payload.get("id")), payload.get("revision"))
                elif op == "desk-handoff":
                    result = await asyncio.to_thread(desk_handoff.handoff, config.data,
                                                     clarifications.clean(payload.get("id", desk_handoff.PARENT)),
                                                     watching=payload.get("watch") is True)
                elif op == "desk-send":
                    result = await asyncio.to_thread(desk_handoff.send, config.data, clarifications.clean(payload.get("id")),
                                                     payload.get("request_id"), payload.get("text"), payload.get("quote"))
                else:
                    result = await asyncio.to_thread(desk_handoff.retry, config.data, clarifications.clean(payload.get("id")))
                desk_wake.set()
                return JSONResponse(result)
            if op == "research-open":
                result = await asyncio.to_thread(project_research.open_chat, config.data, payload.get("context"),
                                                 payload.get("public_name"))
                return JSONResponse(result)
            if op == "research":
                project = clarifications.clean(payload.get("project"), 300)
                request_id = str(UUID(str(payload.get("id"))))
                key = (project, request_id)
                async with research_locks.setdefault(project, asyncio.Lock()):
                    progress = research_progress[key] = {}
                    loop = asyncio.get_running_loop()
                    def publish(calls):
                        loop.call_soon_threadsafe(progress.__setitem__, "calls", calls)
                    try:
                        report = await asyncio.to_thread(project_research.run, config.data, project,
                                                         request_id, payload.get("body"), publish)
                    except ValueError as exc:
                        return JSONResponse({"error": str(exc), "calls": progress.get("calls", [])}, 400)
                    finally:
                        research_progress.pop(key, None)
                return JSONResponse({"report": report})
            if op in ("intake-start", "intake-interpret", "intake-confirm"):
                result = await asyncio.to_thread(service.intake, payload.get("scope"), op.removeprefix("intake-"), payload)
                return JSONResponse(result)
            if op == "shortlist":
                return JSONResponse(await asyncio.to_thread(service.shortlist, payload.get("scope"), payload))
            if op == "discovery-configure":
                await asyncio.to_thread(service.configure, payload.get("scope"), payload)
                return JSONResponse({"message": "发现设置已保存，后台将继续处理。"})
            if op == "discovery-answer":
                fact = await asyncio.to_thread(service.answer, payload.get("question_id"),
                                               clarifications.clean(payload.get("text")))
                return JSONResponse({"message": fact.get("notice", "已记住你的回答。"), "memory": fact})
            if op in ("discovery-ignore", "discovery-retry"):
                operation = service.ignore if op == "discovery-ignore" else service.retry
                await asyncio.to_thread(operation, payload.get("match_id"))
                return JSONResponse({"message": "已暂不考虑此人选。" if op == "discovery-ignore" else "已安排重试。"})
            if op in ("memory-edit", "memory-retract"):
                options = {key: payload[key] for key in ("text", "shared", "expires_on") if key in payload}
                fact = await asyncio.to_thread(knowledge.revise, config.data, payload.get("id"),
                                               payload.get("revision"), retract=op == "memory-retract", **options)
                return JSONResponse({"message": "已撤回这条记忆。" if op == "memory-retract" else "记忆已更新。", "memory": fact})
            if op == "role":
                participant_role = payload.get("participant_role")
                if participant_role not in PARTICIPANT_ROLES:
                    raise ValueError("请选择投资人或创业者。")
                with closing(sqlite3.connect(profile)) as db, db:
                    db.execute("""INSERT INTO profile (id, participant_role) VALUES (1, ?)
                        ON CONFLICT(id) DO UPDATE SET participant_role = excluded.participant_role""",
                        (participant_role,))
                return JSONResponse({"participant_role": participant_role})
            if op == "confirm-investor-preference":
                preference = clarifications.clean(payload.get("preference"))
                if "previous" not in payload:
                    raise ValueError("请先查看当前偏好。")
                with closing(sqlite3.connect(profile)) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    role = db.execute("SELECT participant_role FROM profile WHERE id = 1").fetchone()
                    if role != ("investor",):
                        return JSONResponse({"error": "请先选择投资人身份。"}, 403)
                    row = db.execute("SELECT preference, screening_enabled FROM investor_memory WHERE id = 1").fetchone()
                    current = row[0] if row else None
                    if current != preference and current != payload["previous"]:
                        return JSONResponse({"error": "投资偏好已更新，请重新打开并核对。"}, 409)
                    enabled = payload.get("screening_enabled", False)
                    if type(enabled) is not bool:
                        raise ValueError("请核对初筛授权。")
                    current_enabled = bool(row and row[1])
                    if (enabled != current_enabled and
                            payload.get("previous_enabled", False) != current_enabled):
                        return JSONResponse({"error": "初筛授权已更新，请重新打开并核对。"}, 409)
                    db.execute("""INSERT INTO investor_memory (id, preference, screening_enabled) VALUES (1, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET preference = excluded.preference, screening_enabled = excluded.screening_enabled""",
                               (preference, enabled))
                return JSONResponse({"investor_preference": preference, "screening_enabled": enabled})
            investor_id = payload.get("investor_id")
            if op in ("investor-criteria", "find-investors", "investor-directory", "screen") or (op == "send" and investor_id is not None):
                with closing(sqlite3.connect(profile)) as db:
                    if not business_plan.is_founder(db):
                        return JSONResponse({"error": "请先选择创业者身份。"}, 403)
                    if op == "investor-criteria":
                        project_id = str(UUID(str(payload.get("project_id", ""))))
                        revision = payload.get("revision")
                        if type(revision) is not int or not 0 < revision < 2**63:
                            raise ValueError("请重新选择已确认介绍的项目。")
                        project = db.execute("""SELECT introduction, preference FROM projects
                            WHERE project_id=? AND revision=? AND status='confirmed'""",
                            (project_id, revision)).fetchone()
                        if not project:
                            raise ValueError("请重新选择已确认介绍的项目。")
                if op == "investor-criteria":
                    return JSONResponse(await asyncio.to_thread(investor_search.suggest, *project))
                if op == "screen":
                    url = config.investor_endpoints.get(investor_id)
                    if not url:
                        raise ValueError("请先选择已配置地址的投资人。")
                    request_brief = screening.brief(payload)
                    with clarifications.database(config.data) as db:
                        private_names = [name for project in projects.catalog(db)
                                         for name in disclosures.private_names(db, project["id"])]
                    if not disclosures.safe_source("", request_brief["summary"], private_names):
                        raise ValueError("项目摘要含客户名称。请移除后再初筛，需要时可单独确认补充答复。")
                    context_id = str(UUID(str(payload.get("id", ""))))
                    async with peer_client(url, config.token, skill=screening.SKILL) as (_, client):
                        return JSONResponse(await screening.screen_project(client, request_brief, context_id, config.data))
                if op == "investor-directory":
                    matches = [dict(id=p["id"], name=p["name"], preference=p["preference"], reasons=[],
                                    reachable=p["id"] in config.investor_endpoints) for p in investor_search.PROFILES]
                elif op == "find-investors":
                    matches = investor_search.search(payload.get("criteria"), config.investor_endpoints)
                if op in ("find-investors", "investor-directory"):
                    await asyncio.gather(*(discover(person) for person in matches))
                    return JSONResponse({"matches": matches})
            key = str(UUID(str(payload.get("id", ""))))
            if op == "disclosure-draft":
                result = await asyncio.to_thread(customer_evidence.prepare, config.data, outbox, key, payload)
                return JSONResponse(result)
            if op in ("pilot-sharing", "disclosure-decision"):
                delivery = None
                with clarifications.database(config.data) as db:
                    db.execute("ATTACH DATABASE ? AS outgoing", (str(outbox),))
                    db.execute("BEGIN IMMEDIATE")
                    if op == "pilot-sharing":
                        disclosures.save_settings(db, key, payload)
                    else:
                        delivery = disclosures.decide(db, key, payload)
                if not delivery:
                    return JSONResponse({"message":"试点资料已保存。" if op=="pilot-sharing" else "本次授权已处理。"})
                op, key = "refresh", delivery
            if op == "retry-invitation-screening":
                handler = app.state.invitation_handler
                async with handler.turn_locks.setdefault(key, asyncio.Lock()):
                    with clarifications.database(config.data) as db:
                        review = reception.assessment(db, key)
                    history = reception.turns(config.data, key)
                    if not review or review["status"] != "unavailable" or not history:
                        raise ValueError("这封邀约目前没有需要重试的初筛。")
                    turn = history[-1]
                    await asyncio.to_thread(reception.receive, config.data, key, turn["id"], turn["body"],
                                            config.name, "opening", funding=True)
                return JSONResponse({"message":"已重新检查初筛结果。"})
            if op in ("intro-generate", "intro-answer", "intro-confirm"):
                try:
                    await asyncio.to_thread(project_introduction.change, profile, key,
                                            op.removeprefix("intro-"), payload)
                except PermissionError as exc:
                    return JSONResponse({"error": str(exc)}, 403)
                except project_introduction.ProjectChanged as exc:
                    return JSONResponse({"error": str(exc)}, 409)
                return JSONResponse({"message": "项目介绍已保存。"})
            if op == "assign-project":
                with clarifications.database(config.data) as db:
                    project = projects.assign(db, key, payload)
                return JSONResponse({"project": project})
            if op == "say":
                msg_id = str(UUID(str(payload.get("qid", ""))))
                fact = await asyncio.to_thread(chat_history.owner_message, config.data, key, msg_id,
                                               clarifications.clean(payload.get("body")))
                return JSONResponse({"message": fact["notice"]})
            if op in ("answer", "prepare-memory"):
                qid = str(UUID(str(payload.get("qid",""))))
                answer = clarifications.clean(payload.get("answer"))
                if op == "prepare-memory":
                    question = next((q for q in clarifications.thread(config.data,key) if q["id"] == qid),None)
                    if not question or question["author"] != "handoff":
                        raise ValueError("本机没有这个待答问题。")
                    draft = await asyncio.to_thread(clarifications.draft_memory, question["question"], answer)
                    with clarifications.database(config.data) as db:
                        project = projects.for_task(db, key)
                    draft["project_id"] = project["id"] if project else None
                    return JSONResponse({"draft":draft, "project":project})
                fact = await asyncio.to_thread(clarifications.save_answer, config.data,key,qid,answer,payload.get("memory"))
                message = fact.get("notice") if isinstance(fact, dict) else None
                return JSONResponse({"message": message or "已记住你的回答，对方可以查看。"})
            if op == "reply":
                choice = payload.get("choice")
                if choice not in ("接受", "拒绝"):
                    raise ValueError("请选择接受或拒绝。")
                await asyncio.to_thread(reply_locally, config.data, key, choice, config.name)
                return JSONResponse({"message": f"已{choice}邀约"})
            if op not in ("send", "retry", "refresh", "ask", "opening", "chat"):
                return JSONResponse({"error": "没有这个操作"}, 404)
            with closing(sqlite3.connect(outbox)) as db, db:
                if op == "send":
                    body = payload.get("body")
                    if not isinstance(body, str) or not 1 <= len(body.strip()) <= 2000:
                        raise ValueError("请输入 1 至 2000 字的邀约正文。")
                    url, name = config.peer_url, config.peer_name
                    discovery_match_id = payload.get("discovery_match_id")
                    owner_scope = recipient_scope = None
                    if discovery_match_id:
                        target = service.recipient(discovery_match_id)
                        url, name = target["url"], target["name"]
                        owner_scope = target["scope"]
                        if owner_scope == "investor":
                            owner_scope = "invitation:" + key
                            recipient_scope = "project:" + target["project_id"]
                    elif investor_id is not None:
                        person = next((p for p in investor_search.PROFILES if p["id"] == investor_id), None)
                        if not person or investor_id not in config.investor_endpoints:
                            raise ValueError("此投资人尚未配置可用的 Agent 地址。")
                        url, name = config.investor_endpoints[investor_id], person["name"]
                    if not url:
                        raise ValueError("请先选择要联系的投资人。")
                    with closing(sqlite3.connect(profile)) as owner:
                        founder = business_plan.is_founder(owner)
                        if payload.get("project_id"):
                            pid = str(UUID(str(payload["project_id"])))
                            if (not founder or discovery_match_id or not owner.execute(
                                "SELECT 1 FROM projects WHERE project_id=? AND status='confirmed'", (pid,)
                            ).fetchone()):
                                raise ValueError("请选择这封邀约使用的已确认项目。")
                            owner_scope = "project:" + pid
                    db.execute("""INSERT OR IGNORE INTO sent(id,peer_url,peer_name,body,investor_id,
                        discovery_match_id,owner_scope,recipient_scope,funding_screening) VALUES(?,?,?,?,?,?,?,?,?)""",
                               (key, url, name, body.strip(), investor_id, discovery_match_id, owner_scope, recipient_scope, founder))
                row = db.execute("""SELECT peer_url,body,task_id,investor_id,discovery_match_id,
                    owner_scope,recipient_scope,funding_screening FROM sent WHERE id=?""", (key,)).fetchone()
                if not row or (not row[4] and row[0] != (config.investor_endpoints.get(row[3]) if row[3] else config.peer_url)):
                    raise ValueError("当前对端没有对应的发件记录。")
                if op == "send" and row[4] != discovery_match_id:
                    raise ValueError("同一邀约编号不能更换收件人。")
                if op == "send" and row[3] != investor_id:
                    raise ValueError("同一邀约编号不能更换收件人。")
                if op == "send" and row[5] != owner_scope:
                    raise ValueError("同一邀约编号不能更换所属项目。")
                if op == "send" and row[1] != body.strip():
                    raise ValueError("同一邀约编号不能替换正文。")
                if op in ("ask","chat"):
                    if not row[2]:
                        raise ValueError("请等邀约送达后再提问。")
                    qid = str(UUID(str(payload.get("qid",""))))
                    question = clarifications.clean(payload.get("question"))
                    if op == "chat":
                        with clarifications.database(config.data) as owner_db:
                            pending = owner_db.execute("""SELECT 1 FROM disclosure_requests WHERE channel='screening'
                                AND conversation=? AND message=?""", (key, row[2])).fetchone()
                        if pending:
                            raise ValueError("请在我的 Agent 私聊中处理本次客户名授权。")
                        reply_to = clarifications.clean(payload.get("reply_to"), 64)
                        db.execute("""INSERT OR IGNORE INTO sent_turns(invite,id,body,reply_to,kind)
                            VALUES(?,?,?,?,'unconfirmed')""", (key,qid,question,reply_to))
                        saved = db.execute("SELECT body,reply_to FROM sent_turns WHERE invite=? AND id=?", (key,qid)).fetchone()
                        if saved != (question,reply_to):
                            raise ValueError("不能替换已提交的接话内容。")
                    else:
                        db.execute("INSERT OR IGNORE INTO sent_questions(invite,id,question) VALUES(?,?,?)",
                                   (key,qid,question))
                        saved = db.execute("SELECT question FROM sent_questions WHERE invite=? AND id=?", (key,qid)).fetchone()
                        if saved[0] != question:
                            raise ValueError("同一消息编号不能替换正文。")
            receipt = disclosures.delivery_receipt(service.identity["secret"],"invitation",row[0],key)
            async with peer_client(row[0], config.token,receipt=receipt) as (_, client):
                if op in ("ask","chat"):
                    task = await send_turn(client, key, row[2], qid, question,
                                           {"kind":"chat", "reply_to":reply_to} if op == "chat" else {"kind":"question"})
                elif row[2] and op != "opening":
                    task = await client.get_task(GetTaskRequest(id=row[2]))
                else:
                    task = await deliver(client, row[1], key, config.name, recipient_scope=row[6], funding=bool(row[7]))
                if row[7]:
                    task = await answer_screening(client, key, task, row[1], row[5])
            metadata = MessageToDict(task.metadata)
            turns = metadata.get("reception", [])
            if op == "chat" and not any(t["id"] == qid for t in turns):
                raise ValueError("未取得接话回执，请查看最新进度。")
            questions = metadata.get("clarifications", [])
            if op == "ask" and not any(q["id"] == qid for q in questions):
                raise ValueError("尚未确认对方收到问题，请重试此问题。")
            with closing(sqlite3.connect(outbox)) as db, db:
                db.execute("""UPDATE sent SET task_id=?, state=? WHERE id=? AND (state IS NULL OR state=?)""",
                           (task.id, task.status.state, key, WAITING))
                for m in metadata.get("messages", []):
                    db.execute("INSERT OR IGNORE INTO sent_chat VALUES(?,?,?,?,?,?)",
                               (key,int(m["seq"]),m["event"],m["speaker"],m["text"],m.get("at")))
                for turn in turns:
                    db.execute("""INSERT INTO sent_turns(invite,id,body,kind,text) VALUES(?,?,?,?,?)
                        ON CONFLICT(invite,id) DO UPDATE SET kind=excluded.kind, text=excluded.text
                        WHERE sent_turns.kind IN ('unconfirmed','unavailable','approval')""",
                        (key,turn["id"],turn["body"],turn["kind"],turn["text"]))
                for q in questions:
                    # 迟到的待答回执不能覆盖已经收到的本人原话。
                    db.execute("""UPDATE sent_questions SET answer=?, author=?
                        WHERE invite=? AND id=? AND author IN ('unconfirmed','handoff','approval')""",
                        (q.get("answer"),q["author"],key,q["id"]))
            if op in ("ask","chat"):
                if op == "chat":
                    scope = row[5] or "invitation:" + key
                    with closing(sqlite3.connect(outbox)) as db:
                        previous = db.execute("SELECT text FROM sent_turns WHERE invite=? AND id=?",
                                              (key, reply_to)).fetchone()
                    await asyncio.to_thread(knowledge.capture, config.data, scope, "sent:" + key + ":" + qid,
                                            question, question=previous[0] if previous else "", shared=False)
                return JSONResponse({"message":"消息已送达。"})
            return JSONResponse({"message": "已查看答复" if op == "refresh" else "邀约已送达"})
        except (ValueError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except PermissionError as exc:
            return JSONResponse({"error": str(exc)}, 403)
        except model_usage.BudgetExceeded as exc:
            return JSONResponse({"error": str(exc)}, 429)
        except (TaskNotFoundError, InvalidParamsError) as exc:
            if op == "chat":
                with closing(sqlite3.connect(outbox)) as db, db:
                    db.execute("UPDATE sent_turns SET kind='failed', text=? WHERE invite=? AND id=? AND kind='unconfirmed'",
                               (str(exc),key,qid))
            if op == "ask":
                with closing(sqlite3.connect(outbox)) as db, db:
                    db.execute("""UPDATE sent_questions SET author='failed' WHERE invite=? AND id=?
                                  AND author='unconfirmed'""", (key, qid))
            return JSONResponse({"error":str(exc)}, 409)
        except (A2AError, httpx.HTTPError):
            if op == "screen":
                return JSONResponse({"error": "未取得初筛答复，请检查投资人工作台后重试。"}, 502)
            return JSONResponse({"error": "暂未取得对方回执。请检查对方服务和连接配置，再从发件箱重试。"}, 502)

    app.add_middleware(BaseHTTPMiddleware, dispatch=check_access)
    app.routes.extend([Route("/", home), Route("/workbench", workbench_page),
                       Route("/preferences", preference_page), Route("/workspace/preference-context", preference_context),
                       WebSocketRoute("/workspace/preference-voice", preference_call),
                       Route("/venue/desk-1", start_first_desk),
                       Route("/venue/desk-2", second_desk), Route("/workspace/cohort-session", cohort_session),
                       Route("/venue/desk-3", open_research_desk),
                       Route("/workspace", snapshot), Route("/workspace/venue", venue_snapshot),
                       Route("/workspace/research-progress", research_status),
                       Route("/workspace/desk-session", desk_session),
                       Route("/workspace/discovery", discovery_snapshot),
                       Route("/workspace/shortlist", shortlist_snapshot, methods=["GET"]),
                       Route("/workspace/memories", memories_snapshot),
                       Route("/workspace/bp", upload_bp, methods=["POST"]),
                       Route("/workspace/{op}", action, methods=["POST"])])
    app.mount("/mcp-demo", financing_demo_api.app)
    app.mount("/assets", StaticFiles(directory=ROOT / "web"), name="assets")
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag, env in (("name", "PARTNER_NAME"), ("peer-name", "PARTNER_PEER_NAME"),
                      ("peer-url", "PARTNER_PEER_URL")):
        parser.add_argument("--" + flag, default=os.getenv(env), required=flag == "name" and not os.getenv(env))
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8765")))
    parser.add_argument("--host", default=os.getenv("PARTNER_HOST", "127.0.0.1"))
    parser.add_argument("--public-url", default=os.getenv("PARTNER_PUBLIC_URL"))
    parser.add_argument("--data", type=Path, default=os.getenv("PARTNER_DATA"))
    parser.add_argument("--investor-endpoint", action="append", default=[], metavar="ID=URL",
                        help="为模拟候选人配置 A2A 站点，可多次指定")
    parser.add_argument("--directory-url", default=os.getenv("PARTNER_DIRECTORY_URL", ""), help="共享候选目录地址")
    parser.add_argument("--discovery-interval", type=float, default=60, help="后台检查间隔（秒）")
    parser.add_argument("--daily-token-budget", type=int, default=20000, help="每天模型 token 预算")
    args = parser.parse_args()
    try:
        public = origin(args.public_url or f"http://127.0.0.1:{args.port}")
        peer = origin(args.peer_url) if args.peer_url else ""
        directory_url = origin(args.directory_url) if args.directory_url else ""
        if args.discovery_interval < 0.1 or args.daily_token_budget < 1:
            parser.error("检查间隔须至少 0.1 秒，模型预算须为正数。")
        endpoints = {}
        ids = {p["id"] for p in investor_search.PROFILES}
        for item in args.investor_endpoint:
            investor_id, _, url = item.partition("=")
            if investor_id not in ids or investor_id in endpoints:
                parser.error("请为每位模拟投资人指定唯一的候选 ID。")
            url = origin(url)
            if url == public or url in endpoints.values():
                parser.error("各位投资人须使用各自独立的站点地址。")
            endpoints[investor_id] = url
        if bool(peer) != bool(args.peer_name):
            parser.error("固定对端需要同时设置名称和地址。")
    except ValueError as exc:
        parser.error(str(exc))
    if public == peer:
        parser.error("自己的公开地址和对方地址须指向两个不同实例。")
    config = Instance(args.name, args.peer_name or "", public, peer,
                      args.data or ROOT / ".data/instances" / str(args.port),
                      os.getenv("PARTNER_OWNER_PASSWORD", ""), os.getenv("PARTNER_LINK_TOKEN", ""), endpoints,
                      directory_url, args.discovery_interval, args.daily_token_budget)
    local_hosts = {"127.0.0.1", "::1", "localhost"}
    if (args.host not in local_hosts or urlsplit(public).hostname not in local_hosts) and not (config.password and config.token):
        parser.error("对外监听时，请设置工作台密码 PARTNER_OWNER_PASSWORD 和对端凭据 PARTNER_LINK_TOKEN。")
    uvicorn.run(workspace(config, args.port), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
