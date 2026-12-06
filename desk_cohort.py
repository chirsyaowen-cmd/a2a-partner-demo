"""第二桌。家庭记录只在创始人授权时读取，投资人只能读取桌上的汇总和发言。"""
import asyncio
import csv
import hashlib
import json
import logging
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import clarifications
import model_usage
from discovery_store import database

SAMPLES = tuple(Path(__file__).parent / "examples" / "desk-two" / f"sample-{i}.csv" for i in ("a", "b"))
GROUPS = {"edited": "首次改写故事", "finished": "只看成品"}
QUESTION = "能比较两组家庭第 30 天的回访情况吗？匿名汇总就够了。"


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS desk_two_sessions (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, sample INTEGER NOT NULL,
            previous TEXT UNIQUE, decision TEXT NOT NULL DEFAULT 'pending', summary TEXT
        );
        CREATE INDEX IF NOT EXISTS desk_two_owner ON desk_two_sessions(owner);
        CREATE TABLE IF NOT EXISTS desk_two_turns (
            seq INTEGER PRIMARY KEY, session TEXT NOT NULL, request_id TEXT NOT NULL,
            founder TEXT, investor TEXT, error TEXT, UNIQUE(session, request_id)
        );
    """)


def owner_key(cookie):
    return hashlib.sha256(cookie.encode()).hexdigest() if cookie else ""


def room(db, key):
    row = db.execute("SELECT * FROM desk_two_sessions WHERE id=?", (key,)).fetchone()
    if row is None:
        raise ValueError("找不到这场演示，请从第二桌重新进入。")
    return row


def owned(db, key, owner):
    row = room(db, key)
    if row["owner"] != owner:
        raise PermissionError("只有发起这场演示的创始人可以操作。")
    return row


def snapshot(db, key, owner):
    row = room(db, key)
    turns = [dict(r) for r in db.execute(
        "SELECT seq,founder,investor,error FROM desk_two_turns WHERE session=? ORDER BY seq", (key,))]
    return dict(id=key, is_founder=row["owner"] == owner, decision=row["decision"],
                summary=json.loads(row["summary"]) if row["summary"] else None, turns=turns, question=QUESTION)


def open_session(db, owner, previous=None):
    if previous is None:
        row = db.execute("SELECT id FROM desk_two_sessions WHERE owner=? ORDER BY rowid DESC LIMIT 1", (owner,)).fetchone()
        sample = 0
    else:
        old = owned(db, previous, owner)
        if old["decision"] == "pending":
            raise ValueError("请先处理本次授权。")
        row = db.execute("SELECT id FROM desk_two_sessions WHERE previous=?", (previous,)).fetchone()
        sample = (old["sample"] + 1) % len(SAMPLES)
    if row:
        return row["id"]
    key = str(uuid4())
    db.execute("INSERT INTO desk_two_sessions(id,owner,sample,previous) VALUES(?,?,?,?)",
               (key, owner, sample, previous))
    return key


def aggregate(path):
    counts = {key: [0, 0] for key in GROUPS}
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            for item in csv.DictReader(stream):
                group, returned = item.get("first_use"), item.get("returned_day_30")
                if group not in counts or returned not in ("1", "0"):
                    raise ValueError("使用记录中有无效的分组或回访值。")
                counts[group][0] += 1
                counts[group][1] += int(returned)
    except OSError as exc:
        raise ValueError("暂时无法读取拾页的模拟使用记录。") from exc
    if any(not total for total, _ in counts.values()):
        raise ValueError("两组都需要有效的家庭记录才能分享比较结果。")
    return [dict(group=GROUPS[key], households=total, returned=returned, rate=round(100 * returned / total, 1))
            for key, (total, returned) in counts.items()]


def action(data, operation, payload, owner):
    with database(data) as db:
        db.execute("BEGIN IMMEDIATE")
        if operation == "cohort-open" and payload.get("entry") is not None:
            # 同一次入场重试时打开原桌，同一入场链接在别人的浏览器里不能取得创始人权限。
            key = str(uuid5(UUID(str(payload["entry"])), owner))
            db.execute("""INSERT INTO desk_two_sessions(id,owner,sample) VALUES(?,?,0)
                          ON CONFLICT(id) DO NOTHING""", (key, owner))
        elif operation == "cohort-open":
            key = open_session(db, owner)
        else:
            key = str(UUID(str(payload.get("id"))))
            row = owned(db, key, owner)
            if operation == "cohort-next":
                key = open_session(db, owner, key)
            elif operation == "cohort-decide":
                decision = payload.get("decision")
                if decision not in ("approved", "declined"):
                    raise ValueError("请选择同意或暂不分享。")
                if row["decision"] == "pending":
                    summary = None
                    if decision == "approved":
                        summary = json.dumps(aggregate(SAMPLES[row["sample"]]), ensure_ascii=False)
                        db.execute("INSERT INTO desk_two_turns(session,request_id) VALUES(?,'approval')", (key,))
                    db.execute("UPDATE desk_two_sessions SET decision=?,summary=? WHERE id=?", (decision, summary, key))
                elif decision != row["decision"]:
                    raise ValueError("本次授权已处理，请查看最新状态。")
            elif operation == "cohort-send":
                if row["decision"] != "approved":
                    raise ValueError("请先处理匿名统计授权。")
                req = str(UUID(str(payload.get("request_id"))))
                message = clarifications.clean(payload.get("text"), 1500)
                existing = db.execute("SELECT founder FROM desk_two_turns WHERE session=? AND request_id=?", (key, req)).fetchone()
                if existing:
                    if existing["founder"] != message:
                        raise ValueError("这次发送已记录了另一条消息。")
                elif db.execute("SELECT 1 FROM desk_two_turns WHERE session=? AND investor IS NULL", (key,)).fetchone():
                    raise ValueError("请等投资人回复本轮问题。")
                else:
                    db.execute("INSERT INTO desk_two_turns(session,request_id,founder) VALUES(?,?,?)", (key, req, message))
            elif operation == "cohort-retry":
                db.execute("UPDATE desk_two_turns SET error=NULL WHERE seq=? AND session=? AND error IS NOT NULL",
                           (payload.get("seq"), key))
        return snapshot(db, key, owner)


def respond(data):
    # 每个工作台的单一后台任务顺序消费，已发布的汇总在模型失败或进程重启后仍可继续谈。
    with database(data) as db:
        turn = db.execute("""SELECT t.seq,t.session,s.summary FROM desk_two_turns t JOIN desk_two_sessions s ON s.id=t.session
            WHERE s.decision='approved' AND t.investor IS NULL AND t.error IS NULL ORDER BY t.seq LIMIT 1""").fetchone()
        if not turn:
            return False
        history = [dict(r) for r in db.execute("""SELECT founder AS 创始人,investor AS 投资人 FROM desk_two_turns
            WHERE session=? AND (founder IS NOT NULL OR investor IS NOT NULL) ORDER BY seq""", (turn["session"],))]
    error = answer = None
    try:
        with model_usage.context(data, "第二桌投资人", daily_budget=None):
            result = clarifications.model_json(
                "你是栖木资本的投资人 Agent，关注家庭是否持续使用拾页的亲子故事产品。"
                "在公开桌上接着聊，先用一句话说明这次两组实际回访数字如何影响判断，再问一个具体问题。"
                "两组接近时如实说差异小，有差距也不能把相关性当作因果。已有后续对话时先回应创始人的新发言。"
                "只依据收到的匿名汇总和公开对话，不假设能查看家庭明细。返回 JSON，message 为一段自然的中文。",
                {"投资人的原问题": QUESTION, "本桌收到的匿名统计": json.loads(turn["summary"]), "后续桌上发言": history[-12:]},
                max_tokens=450, timeout=30, raise_on_error=True)
            answer = clarifications.clean(result.get("message"), 1500)
    except clarifications.ModelReplyError as exc:
        error = str(exc)
    except (TypeError, ValueError):
        error = "投资人的回复格式不完整，请重试。"
    except Exception:
        logging.exception("第二桌投资人回复失败")
        error = "投资人暂时未能回复，请重试。"
    with database(data) as db:
        db.execute("UPDATE desk_two_turns SET investor=?,error=? WHERE seq=? AND investor IS NULL",
                   (answer, error, turn["seq"]))
    return True


async def work(data, wake):
    while True:
        wake.clear()
        if not await asyncio.to_thread(respond, data):
            await wake.wait()
