"""Shared, versioned partner directory backed by a small SQLite database."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import ipaddress
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import mandate
import shortlists
import uvicorn
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route


FIELDS = ("stages", "sectors", "support")
MAX_SUMMARY = 8000
MAX_NAME = 160
MAX_FIELD_ITEMS = 30
MAX_FIELD_VALUE = 200
MAX_EVIDENCE_REVISION = 256
MAX_PAGE_SIZE = 500


def _connect(data: Path) -> sqlite3.Connection:
    data.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(data / "directory.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=10000")
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS entries (
            id TEXT PRIMARY KEY,
            owner_id TEXT NOT NULL,
            owner_key_hash TEXT NOT NULL,
            card_json TEXT NOT NULL,
            revision INTEGER NOT NULL,
            active INTEGER NOT NULL CHECK(active IN (0, 1)),
            updated_cursor INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS changes (
            cursor INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            card_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            UNIQUE(entry_id, revision)
        );
        CREATE INDEX IF NOT EXISTS changes_entry ON changes(entry_id, revision);
        CREATE TABLE IF NOT EXISTS owner_credentials (
            owner_id TEXT PRIMARY KEY,
            owner_key_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS directory_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
    """)
    if not db.execute("SELECT 1 FROM directory_meta WHERE key='owner-key-migration-v1'").fetchone():
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM directory_meta WHERE key='owner-key-migration-v1'").fetchone():
            # Earlier releases bound a secret per card. Preserve the first card's
            # credential for each owner, then unify all legacy card rows to it.
            seen = {}
            for row in db.execute("SELECT owner_id,owner_key_hash FROM entries ORDER BY rowid"):
                seen.setdefault(row["owner_id"], row["owner_key_hash"])
            db.executemany("INSERT OR IGNORE INTO owner_credentials(owner_id,owner_key_hash) VALUES(?,?)",
                           seen.items())
            db.executemany("UPDATE entries SET owner_key_hash=? WHERE owner_id=?",
                           ((digest, owner_id) for owner_id, digest in seen.items()))
            db.execute("INSERT INTO directory_meta(key,value) VALUES('owner-key-migration-v1','done')")
        db.commit()
    return db


def _origin(value: object, *, optional: bool = False) -> str:
    if optional and value == "":
        return ""
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("url 必须是 HTTP(S) origin。")
    parts = urlsplit(value)
    if (parts.scheme not in ("https", "http") or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.path not in ("", "/") or parts.query or parts.fragment):
        raise ValueError("url 必须是没有路径、凭据、查询或片段的 HTTP(S) origin。")
    try:
        # Accessing port performs urllib's range and syntax validation.
        port = parts.port
    except ValueError as exc:
        raise ValueError("url 端口无效。") from exc
    host = parts.hostname
    if not host or any(ord(ch) < 33 for ch in host):
        raise ValueError("url 主机名无效。")
    return f"{parts.scheme}://{parts.netloc}".rstrip("/")


def validate_card(value: object, entry_id: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError("卡片必须是 JSON 对象。")
    required = {"id", "owner_id", "kind", "project_id", "name", "url", "summary",
                "fields", "revision", "active", "evidence_revision"}
    if set(value) - {"funding", "project_info"} != required:
        raise ValueError("卡片字段不符合目录 schema。")
    card = dict(value)
    if card["id"] != entry_id:
        raise ValueError("路径中的 entry_id 必须与卡片 id 一致。")
    try:
        owner_id = str(UUID(card["owner_id"]))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("owner_id 必须是 UUID。") from exc
    if card["owner_id"] != owner_id or not isinstance(entry_id, str):
        raise ValueError("owner_id 格式无效。")
    if card["kind"] not in ("investor", "project"):
        raise ValueError("kind 只能是 investor 或 project。")
    if card["kind"] == "investor":
        expected_id = f"{owner_id}:investor"
        if card["project_id"] is not None:
            raise ValueError("投资人卡片的 project_id 必须为空。")
    else:
        try:
            project_id = str(UUID(card["project_id"]))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("项目卡片的 project_id 必须是 UUID。") from exc
        if project_id != card["project_id"]:
            raise ValueError("project_id 格式无效。")
        expected_id = f"{owner_id}:{project_id}"
    if entry_id != expected_id:
        raise ValueError("卡片 id 必须与 owner_id 和 kind/project_id 对应。")
    if not isinstance(card["name"], str) or not 1 <= len(card["name"].strip()) <= MAX_NAME:
        raise ValueError(f"name 必须是 1 至 {MAX_NAME} 字。")
    card["url"] = _origin(card["url"], optional=True)
    if not isinstance(card["summary"], str) or len(card["summary"]) > MAX_SUMMARY:
        raise ValueError(f"summary 必须是 {MAX_SUMMARY} 字以内的文字。")
    fields = card["fields"]
    if not isinstance(fields, dict) or set(fields) != set(FIELDS):
        raise ValueError("fields 必须包含 stages、sectors、support。")
    normalized_fields = {}
    for field in FIELDS:
        values = fields[field]
        if not isinstance(values, list) or len(values) > MAX_FIELD_ITEMS:
            raise ValueError(f"fields.{field} 必须是最多 {MAX_FIELD_ITEMS} 项的文字列表。")
        if any(not isinstance(item, str) or not 1 <= len(item.strip()) <= MAX_FIELD_VALUE for item in values):
            raise ValueError(f"fields.{field} 每项须为 1 至 {MAX_FIELD_VALUE} 字。")
        normalized_fields[field] = [item.strip() for item in values]
    card["fields"] = normalized_fields
    if "project_info" in card:
        if card["kind"] != "project" or not card["active"]:
            raise ValueError("只有公开项目可列出项目名称与进展。")
        card["project_info"] = shortlists.public_info(card["project_info"])
    if "funding" in card:
        card["funding"] = mandate.public_details(card["kind"], card["funding"])
        if not card["active"] and card["funding"]:
            raise ValueError("撤下的卡片不能包含单笔金额或案例。")
    if type(card["revision"]) is not int or not 1 <= card["revision"] < 2**63:
        raise ValueError("revision 必须是正整数。")
    if type(card["active"]) is not bool:
        raise ValueError("active 必须是布尔值。")
    evidence_revision = card["evidence_revision"]
    if (not isinstance(evidence_revision, str) or len(evidence_revision) > MAX_EVIDENCE_REVISION
            or (card["active"] and not evidence_revision)):
        raise ValueError(f"active 卡片的 evidence_revision 必须是 1 至 {MAX_EVIDENCE_REVISION} 字；inactive 卡片可为空。")
    return card


def put_entry(data: Path, entry_id: str, card: object, owner_key: str) -> tuple[dict, int, bool]:
    """CAS-write one card; return (card, change cursor, whether it changed)."""
    valid = validate_card(card, entry_id)
    if not isinstance(owner_key, str) or not 1 <= len(owner_key) <= 512:
        raise ValueError("X-Owner-Key 必须是 1 至 512 字的密钥。")
    key_hash = hashlib.sha256(owner_key.encode("utf-8")).hexdigest()
    encoded = json.dumps(valid, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    with closing(_connect(data)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        credential = db.execute("SELECT owner_key_hash FROM owner_credentials WHERE owner_id=?",
                                 (valid["owner_id"],)).fetchone()
        if credential is None:
            db.execute("INSERT INTO owner_credentials(owner_id,owner_key_hash) VALUES(?,?)",
                       (valid["owner_id"], key_hash))
        elif not hmac.compare_digest(credential["owner_key_hash"], key_hash):
            raise PermissionError("X-Owner-Key 与此 owner_id 已绑定的身份密钥不匹配。")
        old = db.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
        if old:
            if old["owner_id"] != valid["owner_id"]:
                raise PermissionError("此卡片 ID 已绑定其他所有者。")
            if valid["revision"] < old["revision"]:
                raise RevisionConflict("revision 不能回退。")
            if valid["revision"] == old["revision"]:
                if encoded != old["card_json"]:
                    raise RevisionConflict("相同 revision 不能更换卡片内容。")
                return valid, old["updated_cursor"], False
        cursor = db.execute("""INSERT INTO changes(entry_id,revision,card_json)
            VALUES(?,?,?) RETURNING cursor""", (entry_id, valid["revision"], encoded)).fetchone()[0]
        db.execute("""INSERT INTO entries(id,owner_id,owner_key_hash,card_json,revision,active,updated_cursor)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            owner_id=excluded.owner_id,owner_key_hash=excluded.owner_key_hash,
            card_json=excluded.card_json,revision=excluded.revision,
            active=excluded.active,updated_cursor=excluded.updated_cursor""",
                   (entry_id, valid["owner_id"], key_hash, encoded, valid["revision"],
                    int(valid["active"]), cursor))
        return valid, cursor, True


class RevisionConflict(Exception):
    pass


def _authorized(request: Request, token: str) -> bool:
    if not token:
        return True
    supplied = request.headers.get("authorization", "")
    expected = f"Bearer {token}"
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


def create_app(data: Path, token: str = "") -> Starlette:
    data = Path(data)
    with closing(_connect(data)):
        pass

    async def put(request: Request):
        try:
            payload = await request.json()
            card, cursor, changed = put_entry(data, request.path_params["entry_id"], payload,
                                              request.headers.get("x-owner-key", ""))
            return JSONResponse({"entry": card, "cursor": cursor, "changed": changed},
                                status_code=201 if changed else 200)
        except RevisionConflict as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except PermissionError as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def get_entry(request: Request):
        with closing(_connect(data)) as db:
            row = db.execute("SELECT card_json FROM entries WHERE id=?", (request.path_params["entry_id"],)).fetchone()
        if not row:
            return JSONResponse({"error": "未找到目录卡片。"}, status_code=404)
        return JSONResponse({"entry": json.loads(row[0])})

    async def changes(request: Request):
        try:
            after = _query_int(request.query_params.get("after", "0"), "after", minimum=0)
            limit = _query_int(request.query_params.get("limit", "100"), "limit", minimum=1, maximum=MAX_PAGE_SIZE)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        with closing(_connect(data)) as db:
            rows = db.execute("""SELECT cursor,card_json FROM changes WHERE cursor>?
                ORDER BY cursor LIMIT ?""", (after, limit + 1)).fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        cursor = rows[-1]["cursor"] if rows else after
        return JSONResponse({"entries": [json.loads(row["card_json"]) for row in rows],
                             "cursor": cursor, "has_more": has_more})

    async def route_guard(request: Request, call_next):
        if not _authorized(request, token):
            return JSONResponse({"error": "Bearer token 无效。"}, status_code=401,
                                headers={"WWW-Authenticate": "Bearer"})
        return await call_next(request)

    return Starlette(routes=[
        Route("/entries/{entry_id}", put, methods=["PUT"]),
        Route("/entries/{entry_id}", get_entry, methods=["GET"]),
        Route("/changes", changes, methods=["GET"]),
    ], middleware=[Middleware(BaseHTTPMiddleware, dispatch=route_guard)])


def _query_int(raw: str, name: str, *, minimum: int, maximum: int | None = None) -> int:
    if not re.fullmatch(r"\d+", raw):
        raise ValueError(f"{name} 必须是整数。")
    value = int(raw)
    if value < minimum or (maximum is not None and value > maximum):
        raise ValueError(f"{name} 超出允许范围。")
    return value


def _local_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="SQLite-backed shared partner directory")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--data", type=Path, required=True)
    args = parser.parse_args(argv)
    token = os.getenv("PARTNER_LINK_TOKEN", "")
    if not _local_host(args.host) and not token:
        parser.error("非本机监听地址必须设置 PARTNER_LINK_TOKEN。")
    uvicorn.run(create_app(args.data, token), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
