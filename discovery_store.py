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


def settings(db, scope=None):
    sql = """SELECT s.*,m.answers,m.shared,p.info FROM discovery_settings s
             LEFT JOIN discovery_mandates m USING(scope) LEFT JOIN directory_project_info p USING(scope)"""
    rows = db.execute(sql + " ORDER BY s.rowid") if scope is None else db.execute(sql + " WHERE scope=?", (scope,))
    return [dict(row, fields=json.loads(row["fields"]), enabled=bool(row["enabled"]),
                 published=bool(row["published"]), answers=json.loads(row["answers"] or "{}"),
                 shared=json.loads(row["shared"] or "[]"), project_info=json.loads(row["info"] or "{}")) for row in rows]


def cards(db):
    return [json.loads(row[0]) for row in db.execute("SELECT card FROM discovery_directory")]


def save_match(db, match_id, signature, status, reason, *, attempts=0, next_run=0, now):
    row = db.execute("SELECT status, reason, history FROM discovery_matches WHERE id=?", (match_id,)).fetchone()
    history = json.loads(row["history"])
    if (status, reason) != (row["status"], row["reason"]):
        history.append(dict(status=status, reason=reason, at=now))
    db.execute("""
        UPDATE discovery_matches SET signature=?,status=?,reason=?,history=?,attempts=?,next_run=?
        WHERE id=? AND ignored=0
    """, (signature, status, reason, dump(history[-30:]), attempts, next_run, match_id))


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
