"""每位参与者独立运行一份 Web 工作台和 A2A 端点。"""
import argparse
import asyncio
import base64
import binascii
import os
import secrets
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import uvicorn
from a2a.utils.errors import A2AError
from a2a.server.context import ServerCallContext
from a2a.types import GetTaskRequest, ListTasksRequest
from a2a.helpers import get_message_text
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route
from starlette.staticfiles import StaticFiles

from invitation_demo import STATUS_TEXT, WAITING, candidate_app, deliver, peer_client, reply_locally
from memory_demo import LABELS, ROOT, preferences


@dataclass(frozen=True)
class Instance:
    name: str
    peer_name: str
    public_url: str
    peer_url: str
    data: Path
    password: str = ""
    token: str = ""


def origin(value):
    parts = urlsplit(value)
    if (parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None
            or parts.path not in ("", "/") or parts.query or parts.fragment):
        raise ValueError("公开地址必须是完整的 HTTP(S) 站点地址。")
    return value.rstrip("/")


def workspace(config, port):
    app = candidate_app(config.data, port, name=config.name, public_url=config.public_url)
    store = app.state.task_store
    outbox = config.data / "outbox.sqlite"
    with closing(sqlite3.connect(outbox)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS sent (
            id TEXT PRIMARY KEY, peer_url TEXT NOT NULL, peer_name TEXT NOT NULL,
            body TEXT NOT NULL, task_id TEXT, state INTEGER
        )""")

    async def check_access(request, call_next):
        path = request.url.path
        if path == "/a2a":
            if config.token and not secrets.compare_digest(
                request.headers.get("authorization", "").encode(), f"Bearer {config.token}".encode()
            ):
                return PlainTextResponse("需要对端凭据", 401)
        elif path != "/.well-known/agent-card.json":
            if config.password:
                auth = request.headers.get("authorization", "")
                try:
                    login = base64.b64decode(auth[6:], validate=True) if auth.startswith("Basic ") else b""
                except (ValueError, binascii.Error):
                    login = b""
                if not secrets.compare_digest(login, f"owner:{config.password}".encode()):
                    return PlainTextResponse("请使用此工作台的账户登录", 401,
                                             headers={"WWW-Authenticate": 'Basic realm="Partner workspace"'})
            if request.method == "POST" and request.headers.get("x-workspace-action") != "1":
                return PlainTextResponse("请从本工作台发起操作", 403)
        return await call_next(request)

    async def home(request):
        return FileResponse(ROOT / "web/index.html")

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
                                      state=STATUS_TEXT.get(task.status.state, "处理中")))
            if not page.next_page_token:
                break
            query.page_token = page.next_page_token
        with closing(sqlite3.connect(outbox)) as db:
            db.row_factory = sqlite3.Row
            sent = [dict(id=r["id"], body=r["body"], person=r["peer_name"],
                         state=STATUS_TEXT.get(r["state"], "待投递"), task=r["task_id"])
                    for r in db.execute("SELECT * FROM sent ORDER BY rowid DESC")]
        saved = {}
        pref_path = config.data / "preferences.sqlite"
        if pref_path.is_file():
            with closing(sqlite3.connect(pref_path)) as db:
                saved = preferences(db, "demo")
        return JSONResponse(dict(name=config.name, peer=config.peer_name, sent=sent, inbox=inbox,
                                 conditions="，".join(f"{LABELS[k]}：{saved[k]}" for k in LABELS if k in saved)))

    async def action(request):
        op = request.path_params["op"]
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError("请求格式有误。")
            key = str(UUID(str(payload.get("id", ""))))
            if op == "reply":
                choice = payload.get("choice")
                if choice not in ("接受", "拒绝"):
                    raise ValueError("请选择接受或拒绝。")
                await asyncio.to_thread(reply_locally, config.data, key, choice, config.name)
                return JSONResponse({"message": f"已{choice}邀约"})
            if op not in ("send", "retry", "refresh"):
                return JSONResponse({"error": "没有这个操作"}, 404)
            with closing(sqlite3.connect(outbox)) as db, db:
                if op == "send":
                    body = payload.get("body")
                    if not isinstance(body, str) or not 1 <= len(body.strip()) <= 2000:
                        raise ValueError("请输入 1 至 2000 字的邀约正文。")
                    db.execute("INSERT OR IGNORE INTO sent(id,peer_url,peer_name,body) VALUES(?,?,?,?)",
                               (key, config.peer_url, config.peer_name, body.strip()))
                row = db.execute("SELECT peer_url,body,task_id FROM sent WHERE id=?", (key,)).fetchone()
                if not row or row[0] != config.peer_url:
                    raise ValueError("当前对端没有对应的发件记录。")
                if op == "send" and row[1] != body.strip():
                    raise ValueError("同一邀约编号不能替换正文。")
            async with peer_client(row[0], config.token) as (_, client):
                if row[2]:
                    task = await client.get_task(GetTaskRequest(id=row[2]))
                else:
                    task = await deliver(client, row[1], key, config.name)
            with closing(sqlite3.connect(outbox)) as db, db:
                db.execute("""UPDATE sent SET task_id=?, state=? WHERE id=? AND (state IS NULL OR state=?)""",
                           (task.id, task.status.state, key, WAITING))
            return JSONResponse({"message": "已查看答复" if op == "refresh" else "邀约已送达"})
        except (ValueError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except (A2AError, httpx.HTTPError):
            return JSONResponse({"error": "暂未取得对方回执。请检查对方服务和连接配置，再从发件箱重试。"}, 502)

    app.add_middleware(BaseHTTPMiddleware, dispatch=check_access)
    app.routes.extend([Route("/", home), Route("/workspace", snapshot),
                       Route("/workspace/{op}", action, methods=["POST"])])
    app.mount("/assets", StaticFiles(directory=ROOT / "web"), name="assets")
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag, env in (("name", "PARTNER_NAME"), ("peer-name", "PARTNER_PEER_NAME"),
                      ("peer-url", "PARTNER_PEER_URL")):
        parser.add_argument("--" + flag, default=os.getenv(env), required=not os.getenv(env))
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8765")))
    parser.add_argument("--host", default=os.getenv("PARTNER_HOST", "127.0.0.1"))
    parser.add_argument("--public-url", default=os.getenv("PARTNER_PUBLIC_URL"))
    parser.add_argument("--data", type=Path, default=os.getenv("PARTNER_DATA"))
    args = parser.parse_args()
    try:
        public = origin(args.public_url or f"http://127.0.0.1:{args.port}")
        peer = origin(args.peer_url)
    except ValueError as exc:
        parser.error(str(exc))
    if public == peer:
        parser.error("自己的公开地址和对方地址须指向两个不同实例。")
    config = Instance(args.name, args.peer_name, public, peer,
                      args.data or ROOT / ".data/instances" / str(args.port),
                      os.getenv("PARTNER_OWNER_PASSWORD", ""), os.getenv("PARTNER_LINK_TOKEN", ""))
    local_hosts = {"127.0.0.1", "::1", "localhost"}
    if (args.host not in local_hosts or urlsplit(public).hostname not in local_hosts) and not (config.password and config.token):
        parser.error("对外监听时，请设置工作台密码 PARTNER_OWNER_PASSWORD 和对端凭据 PARTNER_LINK_TOKEN。")
    uvicorn.run(workspace(config, args.port), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
