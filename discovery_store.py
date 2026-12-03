"""SQLite state owned by continuous discovery."""
import json
import sqlite3
from contextlib import contextmanager
from hashlib import sha256


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return sha256(dump(value).encode()).hexdigest()


@contextmanager
def database(data):
    db = sqlite3.connect(data / "profile.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def initialize(data):
    data.mkdir(parents=True, exist_ok=True)
    with database(data) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS discovery_settings (
                scope TEXT PRIMARY KEY, enabled INTEGER NOT NULL, published INTEGER NOT NULL,
                summary TEXT NOT NULL, criteria TEXT NOT NULL, fields TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS discovery_mandates (
                scope TEXT PRIMARY KEY, answers TEXT NOT NULL, shared TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS shortlists (
                scope TEXT PRIMARY KEY, required TEXT NOT NULL, priorities TEXT NOT NULL,
                manual TEXT NOT NULL, revision INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS directory_project_info (scope TEXT PRIMARY KEY, info TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS discovery_directory (
                id TEXT PRIMARY KEY, card TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS discovery_publication (
                id TEXT PRIMARY KEY, card TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS discovery_sync (
                id INTEGER PRIMARY KEY CHECK(id=1), cursor INTEGER NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT '', last_sync REAL
            );
            INSERT OR IGNORE INTO discovery_sync(id) VALUES(1);
            CREATE TABLE IF NOT EXISTS discovery_matches (
                id TEXT PRIMARY KEY, scope TEXT NOT NULL, peer_id TEXT NOT NULL,
                session TEXT NOT NULL DEFAULT '', signature TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'queued', reason TEXT NOT NULL DEFAULT '',
                history TEXT NOT NULL DEFAULT '[]', attempts INTEGER NOT NULL DEFAULT 0,
                next_run REAL NOT NULL DEFAULT 0, ignored INTEGER NOT NULL DEFAULT 0,
                visible INTEGER NOT NULL DEFAULT 1,
                UNIQUE(scope,peer_id)
            );
            CREATE TABLE IF NOT EXISTS discovery_model_cache (
                match_id TEXT NOT NULL, input_digest TEXT NOT NULL, result TEXT NOT NULL,
                PRIMARY KEY(match_id,input_digest)
            );
            CREATE TABLE IF NOT EXISTS owner_chat_rules (
                scope TEXT PRIMARY KEY, rules TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS discovery_owner_messages (
                id INTEGER PRIMARY KEY, scope TEXT NOT NULL, text TEXT NOT NULL,
                current INTEGER NOT NULL DEFAULT 1,
                at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            );
            CREATE INDEX IF NOT EXISTS discovery_owner_thread ON discovery_owner_messages(scope,id);
            CREATE UNIQUE INDEX IF NOT EXISTS discovery_current_message ON discovery_owner_messages(scope) WHERE current=1;
            CREATE TABLE IF NOT EXISTS discovery_questions (
                direction TEXT NOT NULL, id TEXT NOT NULL, scope TEXT NOT NULL,
                peer_id TEXT NOT NULL, peer_name TEXT NOT NULL,
                question TEXT NOT NULL, topic TEXT NOT NULL,
                match_id TEXT, session TEXT, target_card TEXT NOT NULL,
                fact_scope TEXT,
                status TEXT NOT NULL DEFAULT 'pending', answer TEXT,
                source_kind TEXT, source_id TEXT, source_revision TEXT,
                evidence_key TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                next_run REAL NOT NULL DEFAULT 0,
                PRIMARY KEY(direction,id)
            );
            CREATE INDEX IF NOT EXISTS discovery_match_questions
                ON discovery_questions(match_id,session);
            CREATE INDEX IF NOT EXISTS discovery_inbox
                ON discovery_questions(direction,status,scope);
        """)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(discovery_owner_messages)")}
        if "speaker" not in columns:
            db.execute("ALTER TABLE discovery_owner_messages ADD COLUMN speaker TEXT NOT NULL DEFAULT 'agent'")
        if "request_id" not in columns:
            db.execute("ALTER TABLE discovery_owner_messages ADD COLUMN request_id TEXT")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS owner_chat_request ON discovery_owner_messages(scope,request_id)")
        columns = {row[1] for row in db.execute("PRAGMA table_info(discovery_questions)")}
        for column, declaration in (("assessment", "TEXT"), ("followup", "TEXT"), ("followup_count", "INTEGER NOT NULL DEFAULT 0"), ("answer_history", "TEXT NOT NULL DEFAULT '[]'")):
            if column not in columns:
                db.execute(f"ALTER TABLE discovery_questions ADD COLUMN {column} {declaration}")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(discovery_matches)")}
        if "priority_basis" not in columns:
            db.execute("ALTER TABLE discovery_matches ADD COLUMN priority_basis TEXT NOT NULL DEFAULT '{}'")


def settings(db, scope=None):
    sql = """SELECT s.*,m.answers,m.shared,p.info,r.rules FROM discovery_settings s
             LEFT JOIN discovery_mandates m USING(scope) LEFT JOIN directory_project_info p USING(scope)
             LEFT JOIN owner_chat_rules r USING(scope)"""
    rows = db.execute(sql + " ORDER BY s.rowid") if scope is None else db.execute(sql + " WHERE scope=?", (scope,))
    return [dict(row, rules=json.loads(row["rules"]) if row["rules"] else None, fields=json.loads(row["fields"]), enabled=bool(row["enabled"]),
                 published=bool(row["published"]), answers=json.loads(row["answers"] or "{}"),
                 shared=json.loads(row["shared"] or "[]"), project_info=json.loads(row["info"] or "{}")) for row in rows]


def cards(db):
    return [json.loads(row[0]) for row in db.execute("SELECT card FROM discovery_directory")]


def save_match(db, match_id, signature, status, reason, *, priority_basis=None, attempts=0, next_run=0, now):
    row = db.execute("SELECT status, reason, history FROM discovery_matches WHERE id=?", (match_id,)).fetchone()
    history = json.loads(row["history"])
    if (status, reason) != (row["status"], row["reason"]):
        history.append(dict(status=status, reason=reason, at=now))
    db.execute("""
        UPDATE discovery_matches SET signature=?,status=?,reason=?,history=?,attempts=?,next_run=?,priority_basis=?
        WHERE id=? AND ignored=0
    """, (signature, status, reason, dump(history[-30:]), attempts, next_run, dump(priority_basis or {}), match_id))


def recommend(db, scope, text):
    current = db.execute("SELECT text FROM discovery_owner_messages WHERE scope=? AND current=1", (scope,)).fetchone()
    if current and current[0] == text:
        return
    if current:
        db.execute("UPDATE discovery_owner_messages SET current=0 WHERE scope=? AND current=1", (scope,))
    if text:
        db.execute("INSERT INTO discovery_owner_messages(scope,text) VALUES(?,?)", (scope, text))


def owner_threads(db, role):
    rooms = {}
    for row in db.execute("""
        SELECT m.scope,m.text,m.at,m.speaker,p.filename FROM discovery_owner_messages m
        LEFT JOIN projects p ON m.scope='project:' || p.project_id
        WHERE (?='investor' AND m.scope='investor') OR (?='founder' AND p.project_id IS NOT NULL)
        ORDER BY m.id
    """, (role, role)):
        scope = row["scope"]
        room = rooms.setdefault(scope, dict(scope=scope, project=row["filename"], messages=[]))
        room["messages"].append(dict(text=row["text"], at=row["at"], speaker=row["speaker"]))
    return sorted(rooms.values(), key=lambda room: room["messages"][-1]["at"], reverse=True)


def match_questions(db, match_id, session=None):
    if session is None:
        query = """SELECT * FROM discovery_questions WHERE direction='out' AND match_id=?
                   ORDER BY rowid"""
        params = (match_id,)
    else:
        query = """SELECT * FROM discovery_questions WHERE direction='out' AND match_id=?
                   AND session=? ORDER BY rowid"""
        params = (match_id, session)
    return list(db.execute(query, params))
