"""邀约内的公开发言按收件方落库顺序排列。私有草稿和记忆授权不进入聊天记录。"""
import sqlite3

import knowledge
from contextlib import closing
from datetime import datetime, timezone


def append(db, task, key, speaker, text, *, legacy=False):
    at = None if legacy else datetime.now(timezone.utc).isoformat(timespec="seconds")
    db.execute("""INSERT OR IGNORE INTO chat_messages(task, event, speaker, text, at)
                  VALUES(?,?,?,?,?)""", (task, key, speaker, text, at))


def begin_input(db, task, key, body, *, speaker="sender"):
    """先保存发言及其作者，再等待模型处理。"""
    db.execute("BEGIN IMMEDIATE")
    row = db.execute("SELECT json_extract(status,'$.state') FROM tasks WHERE id=?", (task,)).fetchone()
    if not row or row[0] != "TASK_STATE_INPUT_REQUIRED":
        return False
    old = db.execute("SELECT text FROM chat_messages WHERE task=? AND event=?", (task,key)).fetchone()
    if old and old[0] != body:
        raise ValueError("不能替换已经发出的消息。")
    append(db, task, key, speaker, body)
    return True


def turn(db, task, key, body, kind, text, *, legacy=False, failure_id=None):
    if key != "opening":
        append(db, task, f"turn:{key}:input", "sender", body, legacy=legacy)
    speaker = "system" if kind == "unavailable" else "agent"
    event = f"turn:{key}:{speaker}" if failure_id is None else f"screening-failure:{failure_id}"
    append(db, task, event, speaker, text, legacy=legacy)


def question(db, task, key, body, agent_answer, *, legacy=False, pending_text="这个问题需要本人确认，我已帮你转达。"):
    append(db, task, f"question:{key}", "sender", body, legacy=legacy)
    if agent_answer:
        append(db, task, f"quote:{key}", "agent", agent_answer, legacy=legacy)
    else:
        append(db, task, f"handoff:{key}", "agent",
               pending_text, legacy=legacy)


def initialize(data):
    with closing(sqlite3.connect(data / "inbox.sqlite")) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_messages'").fetchone():
            return
        db.execute("""CREATE TABLE chat_messages (
            seq INTEGER PRIMARY KEY, task TEXT NOT NULL, event TEXT NOT NULL,
            speaker TEXT NOT NULL, text TEXT NOT NULL, at TEXT, UNIQUE(task,event)
        )""")
        # 旧版只保存了各类消息的相对顺序，沿用旧版展示顺序，不补造发送时间。
        for task, key, body, kind, text in db.execute("SELECT * FROM reception_turns ORDER BY rowid"):
            turn(db, task, key, body, kind, text, legacy=True)
        for task, key, body, answer, author in db.execute(
            "SELECT task,id,question,answer,author FROM questions ORDER BY rowid"
        ):
            question(db, task, key, body, answer if author == "agent" else None, legacy=True)
            if author == "owner":
                append(db, task, f"answer:{key}", "owner", answer, legacy=True)


def messages(data, task):
    with closing(sqlite3.connect(data / "inbox.sqlite")) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(
            "SELECT seq,event,speaker,text,at FROM chat_messages WHERE task=? ORDER BY seq", (task,))]


def owner_message(data, task, key, text):
    from clarifications import database
    with database(data) as db:
        db.execute("BEGIN IMMEDIATE")
        event = "owner:" + key
        old = db.execute("SELECT text FROM chat_messages WHERE task=? AND event=?", (task, event)).fetchone()
        if old:
            if old[0] != text:
                raise ValueError("不能替换已经发出的消息。")
            return knowledge.write_fact(db,knowledge.scope_of(db,task),task+":"+event,"",text,pending=True)
        row = db.execute("SELECT json_extract(status,'$.state') FROM tasks WHERE id=?", (task,)).fetchone()
        if not row or row[0] != "TASK_STATE_INPUT_REQUIRED":
            raise ValueError("请在自己的待答复邀约中发言。")
        append(db, task, event, "owner", text)
        return knowledge.write_fact(db,knowledge.scope_of(db,task),task+":"+event,"",text,pending=True)
