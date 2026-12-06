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
OPENING = [
    {"role": "investor", "text": "上次看了拾页的绘本。第一晚讲完以后，家长还会怎么用它？"},
    {"role": "founder", "text": "有些家长直接讲生成的故事，也有人把孩子当天的经历改写进去。我们按这两种首次用法做了回访。"},
]
SOURCE = "绘本家庭使用台账"
SHARED_FILE = "家庭第 30 天回访对照表"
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
        CREATE TABLE IF NOT EXISTS desk_two_questions (
            seq INTEGER PRIMARY KEY, session TEXT NOT NULL, request_id TEXT NOT NULL, question TEXT NOT NULL,
            phase TEXT NOT NULL DEFAULT 'assess', source_group TEXT, reason TEXT,
            evidence TEXT, answer TEXT, error TEXT, UNIQUE(session, request_id)
        );
    """)
    # 旧会谈保留当时已公开的对话。仍在等授权的原问题沿用原来的分享范围。
    db.execute("""INSERT OR IGNORE INTO desk_two_questions(session,request_id,question,phase,source_group,reason)
        SELECT id,'opening',?,'pending','both','核对两组家庭第 30 天的回访情况。'
        FROM desk_two_sessions WHERE decision='pending'""", (QUESTION,))


def owner_key(cookie):
    return hashlib.sha256(cookie.encode()).hexdigest() if cookie else ""


def room(db, key):
    row = db.execute("SELECT * FROM desk_two_sessions WHERE id=?", (key,)).fetchone()
    if row is None:
        raise ValueError("找不到这场演示，请从第二桌重新进入。")
    return row


def owned(db, key, owner):
    row = room(db, key)
    if not owner or row["owner"] != owner:
        raise PermissionError("请在发起这场演示的浏览器操作。")
    return row


def snapshot(db, key, owner):
    row = room(db, key)
    private = bool(owner and row["owner"] == owner)
    questions = []
    for q in db.execute("SELECT * FROM desk_two_questions WHERE session=? ORDER BY seq", (key,)):
        published = q["phase"] == "sent"
        item = dict(seq=q["seq"], text=q["question"], answer=q["answer"], opening=q["request_id"] == "opening",
                    phase=q["phase"] if private or published or q["phase"] == "declined" else "waiting")
        if published and q["evidence"]:
            item["summary"] = json.loads(q["evidence"])
        if private:
            item.update(group=q["source_group"], reason=q["reason"], error=q["error"])
        questions.append(item)
    legacy = None
    if row["decision"] in ("approved", "declined"):
        legacy = dict(question=QUESTION, decision=row["decision"],
                      summary=json.loads(row["summary"]) if row["summary"] else None,
                      turns=[dict(t) for t in db.execute("SELECT seq,founder,investor,error FROM desk_two_turns "
                                                        "WHERE session=? ORDER BY seq", (key,))])
    opening = OPENING if row["decision"] == "chat" else [
        {"role": "founder", "text": "家长可以直接拿生成的绘本讲给孩子听，也有人会把孩子当天的经历写进故事里。我想知道，这些家庭是不是更常回来。"}]
    return dict(id=key, is_owner=private, opening=opening, questions=questions, legacy=legacy)


def open_session(db, owner, previous=None):
    if previous is None:
        row = db.execute("SELECT id FROM desk_two_sessions WHERE owner=? ORDER BY rowid DESC LIMIT 1", (owner,)).fetchone()
        sample = 0
    else:
        old = owned(db, previous, owner)
        if active_question(db, previous):
            raise ValueError("请先处理本轮问题。")
        row = db.execute("SELECT id FROM desk_two_sessions WHERE previous=?", (previous,)).fetchone()
        sample = (old["sample"] + 1) % len(SAMPLES)
    if row:
        return row["id"]
    key = str(uuid4())
    db.execute("INSERT INTO desk_two_sessions(id,owner,sample,previous,decision) VALUES(?,?,?,?,'chat')",
               (key, owner, sample, previous))
    return key


def active_question(db, key):
    return db.execute("""SELECT seq FROM desk_two_questions WHERE session=?
        AND phase NOT IN ('sent','declined') LIMIT 1""", (key,)).fetchone()


def aggregate(path, selected="both"):
    counts = {key: [0, 0] for key in GROUPS if selected in ("both", key)}
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            for item in csv.DictReader(stream):
                group, returned = item.get("first_use"), item.get("returned_day_30")
                if group not in GROUPS or returned not in ("1", "0"):
                    raise ValueError("使用记录中有无效的分组或回访值。")
                if group not in counts:
                    continue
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
        if not owner:
            raise PermissionError("请先从会场进入本桌。")
        if operation == "cohort-open" and payload.get("entry") is not None:
            key = str(uuid5(UUID(str(payload["entry"])), owner))
            db.execute("""INSERT INTO desk_two_sessions(id,owner,sample,decision) VALUES(?,?,0,'chat')
                          ON CONFLICT(id) DO NOTHING""", (key, owner))
        elif operation == "cohort-open":
            key = open_session(db, owner)
        else:
            key = str(UUID(str(payload.get("id"))))
            owned(db, key, owner)
            if operation == "cohort-next":
                key = open_session(db, owner, key)
            elif operation == "cohort-send":
                req = str(UUID(str(payload.get("request_id"))))
                question = clarifications.clean(payload.get("text"), 1500)
                existing = db.execute("SELECT question FROM desk_two_questions WHERE session=? AND request_id=?",
                                      (key, req)).fetchone()
                if existing:
                    if existing["question"] != question:
                        raise ValueError("这次发送已记录了另一条问题。")
                elif active_question(db, key):
                    raise ValueError("请先完成本轮问答。")
                else:
                    db.execute("INSERT INTO desk_two_questions(session,request_id,question) VALUES(?,?,?)",
                               (key, req, question))
            elif operation == "cohort-decide":
                q = db.execute("SELECT phase,evidence FROM desk_two_questions WHERE session=? AND seq=?",
                               (key, payload.get("seq"))).fetchone()
                decision = payload.get("decision")
                if not q or decision not in ("approved", "declined"):
                    raise ValueError("请选择本轮授权卡上的操作。")
                target = "retrieve" if decision == "approved" else "declined"
                if q["phase"] == "pending":
                    db.execute("UPDATE desk_two_questions SET phase=? WHERE session=? AND seq=?",
                               (target, key, payload["seq"]))
                elif not (q["phase"] == target or decision == "approved" and
                          (q["phase"] == "compose" or q["phase"] == "sent" and q["evidence"])):
                    raise ValueError("本次授权已处理或尚未发起。")
            elif operation == "cohort-retry":
                if payload.get("legacy"):
                    db.execute("UPDATE desk_two_turns SET error=NULL WHERE session=? AND seq=? AND investor IS NULL",
                               (key, payload.get("seq")))
                else:
                    db.execute("UPDATE desk_two_questions SET error=NULL WHERE session=? AND seq=?",
                               (key, payload.get("seq")))
        return snapshot(db, key, owner)


def assess(question, history):
    result = clarifications.model_json(
        "你是拾页工作室的创业者 Agent。结合开场、群聊上下文和当前问题，判断是否需要本轮授权查表。"
        "只有家庭首次用法、第30天回访、留存对比有模拟资料。泛指证据、数据时结合上下文判断。"
        "需要回访证据时返回 group（both、edited 或 finished）和 reason（一句解释这份资料能核实什么）。"
        "只查一个组时限定该组；比较时用 both。无需查表或资料不支持时返回 group=none 和 message，"
        "直接简答或说明缺什么资料。不臆造数字、事实或个人信息。",
        {"开场": OPENING, "最近群聊": history, "当前问题": question,
         "可申请资料": {SOURCE: GROUPS, "可分享指标": "分组家庭数、第30天回访数及回访率"}},
        max_tokens=400, timeout=30, raise_on_error=True)
    group = result.get("group")
    if group == "none":
        return dict(phase="sent", answer=clarifications.clean(result.get("message"), 1000))
    if group not in ("both", *GROUPS):
        raise ValueError("无效的查询范围")
    return dict(phase="pending", source_group=group, reason=clarifications.clean(result.get("reason"), 500))


def respond(data):
    with database(data) as db:
        q = db.execute("""SELECT q.*,s.sample FROM desk_two_questions q JOIN desk_two_sessions s ON s.id=q.session
            WHERE phase IN ('assess','retrieve','compose') AND q.error IS NULL ORDER BY seq LIMIT 1""").fetchone()
        if q and q["phase"] == "assess":
            history = [dict(r) for r in db.execute("""SELECT question,answer,phase FROM desk_two_questions
                WHERE session=? AND seq<? ORDER BY seq DESC LIMIT 6""", (q["session"], q["seq"]))][::-1]
    if not q:
        return respond_legacy(data)
    try:
        if q["phase"] == "retrieve":
            evidence = aggregate(SAMPLES[q["sample"]], q["source_group"])
            update = dict(phase="compose", evidence=json.dumps(evidence, ensure_ascii=False))
        elif q["phase"] == "assess":
            with model_usage.context(data, "第二桌 · 申请证据", daily_budget=None):
                update = assess(q["question"], history)
        else:
            with model_usage.context(data, "第二桌 · 整理证据", daily_budget=None):
                result = clarifications.model_json(
                    "你是拾页工作室的创业者 Agent，直接答复栖木资本的真人投资人。"
                    "只依据这份获准的匿名汇总。先用一句口语直接答原问题，带上各组回访数、家庭数及回访率。"
                    "只在问到比较或原因时用一句话说明证据局限。不追加研究建议。尽量在100字内。返回 JSON 的 message。",
                    {"问题": q["question"], "资料": SHARED_FILE, "批准的统计": json.loads(q["evidence"])},
                    max_tokens=450, timeout=30, raise_on_error=True)
                update = dict(phase="sent", answer=clarifications.clean(result.get("message"), 1200))
    except clarifications.ModelReplyError as exc:
        update = dict(error=str(exc))
    except (TypeError, ValueError) as exc:
        update = dict(error=str(exc) if q["phase"] == "retrieve" else "模型回复格式不完整，请重试。")
    except Exception:
        logging.exception("第二桌证据问答失败")
        update = dict(error="这一步未完成，请重试。")
    with database(data) as db:
        fields = ",".join(f"{column}=?" for column in update)
        db.execute(f"UPDATE desk_two_questions SET {fields} WHERE seq=? AND phase=? AND error IS NULL",
                   (*update.values(), q["seq"], q["phase"]))
    return True


def respond_legacy(data):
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
