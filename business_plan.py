"""创业者授权接待 Agent 引用的 PDF 文字。"""
import asyncio
import json
import sqlite3
from contextlib import closing
from tempfile import TemporaryFile
from textwrap import wrap
from uuid import UUID, uuid4

from starlette.responses import JSONResponse

MAX_FILE = 10 * 1024 * 1024
MAX_TEXT = 32000


def initialize(data):
    with closing(sqlite3.connect(data / "profile.sqlite")) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS profile (
            id INTEGER PRIMARY KEY CHECK (id = 1), participant_role TEXT NOT NULL
        )""")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS projects (
            project_id TEXT PRIMARY KEY, version TEXT NOT NULL, filename TEXT NOT NULL,
            pages INTEGER NOT NULL, passages TEXT NOT NULL, active INTEGER NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1, introduction TEXT NOT NULL DEFAULT '',
            facts TEXT NOT NULL DEFAULT '[]', question TEXT NOT NULL DEFAULT '',
            answer TEXT NOT NULL DEFAULT '', preference TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'draft'
        )""")
        columns = {column[1] for column in db.execute("PRAGMA table_info(projects)")}
        if "fa_history" not in columns:
            db.execute("ALTER TABLE projects ADD COLUMN fa_history TEXT NOT NULL DEFAULT '[]'")
        if "name" not in columns:
            db.execute("ALTER TABLE projects ADD COLUMN name TEXT NOT NULL DEFAULT ''")
        db.execute("""CREATE VIEW IF NOT EXISTS project_names AS SELECT project_id AS id,
                      coalesce(nullif(name,''), filename) AS name FROM projects""")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS active_bp ON projects(active) WHERE active=1")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='business_plan'").fetchone():
            db.execute("""INSERT INTO projects(project_id,version,filename,pages,passages,active)
                          SELECT version,version,filename,pages,passages,1 FROM business_plan""")
            db.execute("DROP TABLE business_plan")


def sources(db, project_id=None):
    row = db.execute("""SELECT version, passages FROM owner.projects, owner.profile
                        WHERE participant_role='founder' AND pages>0 AND
                              ((? IS NULL AND active=1) OR project_id=?)""", (project_id, project_id)).fetchone()
    if not row:
        return []
    return [dict(id=f"bp:{row[0]}:{index}", topic=f"BP 第{page}页", fact=text,
                 page=page, expires_on=None)
            for index, (page, text) in enumerate(json.loads(row[1]))]


def is_founder(db):
    return db.execute("SELECT 1 FROM profile WHERE id=1 AND participant_role='founder'").fetchone() is not None


async def extract(file):
    file.seek(0)
    if not file.read(8).startswith(b"%PDF-"):
        raise ValueError("请选择 PDF 文件。")
    file.seek(0)
    process = await asyncio.create_subprocess_exec(
        "pdftotext", "-enc", "UTF-8", "-l", "101", "-", "-", stdin=file,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    output = bytearray()
    try:
        async with asyncio.timeout(15):
            while chunk := await process.stdout.read(16384):
                output.extend(chunk)
                if len(output) > 256 * 1024:
                    raise ValueError("BP 文字过多，请精简至 32000 字以内。")
            if await process.wait():
                raise ValueError("无法读取 PDF，请使用完整且未加密的文件。")
    finally:
        if process.returncode is None:
            process.kill()
            await process.communicate()
    pages = output.decode("utf-8").removesuffix("\f").split("\f")
    if len(pages) > 100:
        raise ValueError("请上传 100 页以内的 PDF。")
    passages = []
    count = 0
    for number, page in enumerate(pages, 1):
        text = " ".join(page.split())
        count += len(text)
        if count > MAX_TEXT:
            raise ValueError("BP 文字过多，请精简至 32000 字以内。")
        passages.extend((number, part) for part in wrap(text, width=600, break_on_hyphens=False))
    if not passages:
        raise ValueError("未读到文字。扫描件请先识别文字（OCR），再上传。")
    return len(pages), passages


async def upload(request, profile):
    with closing(sqlite3.connect(profile)) as db:
        if not is_founder(db):
            return JSONResponse({"error": "仅创业者可以上传 BP。"}, 403)
    filename = request.query_params.get("name", "BP.pdf").strip()
    if not 0 < len(filename) <= 255 or not filename.lower().endswith(".pdf"):
        return JSONResponse({"error": "请选择 PDF 文件。"}, 400)
    try:
        with TemporaryFile(buffering=0) as file:
            async for chunk in request.stream():
                if file.tell() + len(chunk) > MAX_FILE:
                    return JSONResponse({"error": "PDF 须在 10 MB 以内。"}, 413)
                file.write(chunk)
            pages, passages = await extract(file)
    except (ValueError, TimeoutError) as exc:
        return JSONResponse({"error": str(exc) or "读取超时，请精简 PDF 后重试。"}, 400)
    except FileNotFoundError:
        return JSONResponse({"error": "服务端缺少 PDF 读取工具 pdftotext。"}, 503)
    with closing(sqlite3.connect(profile)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not is_founder(db):
            return JSONResponse({"error": "当前身份已更改。"}, 403)
        target = request.query_params.get("project")
        current = db.execute("SELECT project_id FROM projects WHERE active=1").fetchone()
        version = str(uuid4())
        project_id = version
        if target is None and current:
            project_id = current[0]
        elif target is not None and target != "new":
            try:
                project_id = str(UUID(target))
            except ValueError:
                return JSONResponse({"error": "项目编号无效。"}, 400)
            row = db.execute("SELECT revision FROM projects WHERE project_id=?", (project_id,)).fetchone()
            if not row or str(row[0]) != request.query_params.get("revision"):
                return JSONResponse({"error": "项目已更新，请重新打开后再上传。"}, 409)
        db.execute("UPDATE projects SET active=0 WHERE active=1")
        # 同项目更新材料时保留本人回答，介绍须按新版 BP 重新生成并确认。
        db.execute("""INSERT INTO projects(project_id,version,filename,pages,passages,active)
                      VALUES(?,?,?,?,?,1) ON CONFLICT(project_id) DO UPDATE SET
                      version=excluded.version,filename=excluded.filename,pages=excluded.pages,
                      passages=excluded.passages,active=1,introduction='',facts='[]',status='draft',
                      question=CASE WHEN answer='' AND fa_history='[]' THEN '' ELSE question END,revision=revision+1""",
                   (project_id, version, filename, pages, json.dumps(passages, ensure_ascii=False)))
        revision = db.execute("SELECT revision FROM projects WHERE project_id=?", (project_id,)).fetchone()[0]
    return project_id, revision, {"filename": filename, "pages": pages}
