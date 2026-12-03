"""创业者工作台的试点资料，以及只在原问题生效的客户名授权。"""
import hashlib
import hmac
import json
import re
import unicodedata
from contextvars import ContextVar
from uuid import uuid4

from business_plan import is_founder

import chat_history
import projects

incoming_receipt = ContextVar("incoming_receipt", default="")

WAITING = "已请创始人确认能否分享客户名称。"
DECLINED = "客户名称暂不方便分享。"
CONSENT_ACTION = "customer_consent"
CONSENT_INSTRUCTION = (
    '如果对方想知道、猜测或间接确认试点客户身份，即使是“能举一个具体例子吗”这样的追问，'
    '也应优先返回 {"action":"customer_consent"}。只问数量或行业不需要此操作。'
)
PARTIES = r"(?:客户|合作方|试点方|试点企业|试点单位|合作伙伴)"
COMPANIES = r"(?:公司|企业|机构|品牌|客户|工厂|厂商|单位)"
IDENTITY = re.compile("|".join((
    r"哪(?:一|几|些|个)?(?:家|间|个)?" + COMPANIES,
    r"哪(?:一|几)?家(?:企业|公司)?(?:正在|在|参与|参加|有)?(?:试点|试用)|哪(?:一|几)?家(?:呢|呀|啊)?[？?。！!]*$",
    PARTIES + r".{0,14}(?:名单|名(?:字|称)?|叫(?:什么|啥)|全称|简称|是谁|有谁|都有谁|哪家|包括谁)",
    PARTIES + r"(?:都有|有哪些|分别是)(?:谁|哪些公司|[？?。！!]*$)",
    r"(?:谁|哪些企业).{0,10}(?:试用|合作|试点|是.*客户)",
    r"(?:点名|举例|列举|透露|列出|举个).{0,12}(?:客户|试点方|合作方|公司)",
    r"(?:是不是|是否|有没有|包括|包含|是).{0,25}(?:公司|集团|工厂).{0,5}(?:吗|么|[?？]|$)",
    r"(?:公司|集团).{0,12}(?:是.{0,6}客户|参与试点|试用).{0,3}(?:吗|么|[?？])",
    r"\b(?:which|what|name|list|who)\b.{0,30}\b(?:companies|company|clients?|customers?|pilots?)\b",
)), re.I)
# Only prefill a client identity when the private BP explicitly describes an existing pilot.
COMPANY = r"([A-Za-z0-9一-鿿·（）() -]{1,45}?(?:公司|集团|工厂))"
BP_CUSTOMER = re.compile(r"(?:试点客户(?:名称)?(?:是|为|包括|[：:])\s*" + COMPANY + r"|" +
                         COMPANY + r"(?:正在参与试点|正在试点|参与试点|是我们的试点客户))")
PILOT_EXAMPLE = re.compile(r"(?:其中(?:一[家个])?(?:是|为)|包括)\s*" + COMPANY)
AGGREGATE = re.compile(r"(?:请问|请介绍|你们|你们的|目前|现在|已经|有|共|一共|多少家|几家|试点|客户|"
                       r"企业|公司|数量|的|所属|分别|来自|属于|什么|哪些|哪个|行业|涵盖|覆盖|涉及|分布在|是|和|与|及|、|[，,。？?\s])+")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS peer_receipts (
        channel TEXT NOT NULL, context TEXT NOT NULL, digest TEXT NOT NULL,
        PRIMARY KEY(channel,context))""")
    db.execute("""CREATE TABLE IF NOT EXISTS pilot_sharing (
        project_id TEXT PRIMARY KEY, pilot_count INTEGER, industry TEXT NOT NULL,
        customer_names TEXT NOT NULL, version TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS disclosure_requests (
        id TEXT PRIMARY KEY, channel TEXT NOT NULL, conversation TEXT NOT NULL,
        message TEXT NOT NULL, question TEXT NOT NULL, decision TEXT, reply TEXT,
        UNIQUE(channel,conversation,message))""")


def delivery_receipt(secret, channel, peer, context):
    payload = json.dumps([channel, peer, context]).encode()
    return hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()


def check_receipt(db, channel, context, token, *, bind=False):
    """Only the originating workspace can follow a bound invitation or discovery question."""
    digest = ""
    if isinstance(token, str) and re.fullmatch(r"[a-f0-9]{64}", token):
        digest = hashlib.sha256(token.encode()).hexdigest()
    if bind and digest:
        db.execute("INSERT OR IGNORE INTO peer_receipts VALUES(?,?,?)", (channel, context, digest))
    row = db.execute("SELECT digest FROM peer_receipts WHERE channel=? AND context=?", (channel, context)).fetchone()
    if row and channel == "invitation" and not token:
        protected = db.execute("""SELECT 1 FROM disclosure_requests WHERE conversation=?
                                  AND channel IN ('question','turn') LIMIT 1""", (context,)).fetchone()
        if not protected:
            return
    if row and not hmac.compare_digest(row[0], digest):
        raise ValueError("请从发起这次对话的工作台查看或回复。")


def pilot_settings(db, project_id):
    row = db.execute("SELECT * FROM pilot_sharing WHERE project_id=?", (project_id,)).fetchone()
    return dict(row) if row else dict(pilot_count=None, industry="", customer_names="", version="")


def normalize(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def private_names(db, project_id):
    settings = pilot_settings(db, project_id)
    names = settings["customer_names"].splitlines()
    row = db.execute("SELECT passages FROM projects WHERE project_id=?", (project_id,)).fetchone()
    passages = json.loads(row[0]) if row else []
    for _, passage in passages:
        for sentence in re.split(r"[。；;！!\n]", passage):
            if "试点" not in sentence or re.search(r"尚未|拟|可能|意向|洽谈|计划|没有|并非|不是|曾|终止|退出|不再|预计|考虑", sentence):
                continue
            for clause in re.split(r"[，,]", sentence):
                clause = clause.strip()
                match = BP_CUSTOMER.fullmatch(clause) if "试点" in clause else PILOT_EXAMPLE.fullmatch(clause)
                if match:
                    names.append(match[match.lastindex].strip())
    return list(dict.fromkeys(names))


def mentions(text, names):
    normalized = normalize(text)
    return any(normalize(name) in normalized for name in names if name.strip())


def pilot_question(text):
    # “行业名称”指行业。先归一化，保留同一问题中单独索要客户名的部分。
    return re.sub(r"行业(?:的)?(?:名称|名字|全称|简称)", "行业", normalize(text))


def asks_identity(question, names=()):
    return bool(IDENTITY.search(pilot_question(question))) or mentions(question, names)


def safe_source(question, text, names):
    if asks_identity(question, names) or mentions(text, names):
        return False
    # Older reusable answers can mix customer identities and aggregate facts in one sentence.
    return not (re.search(r"公司|集团|有限公司|Inc\.|\bLLC\b|\bLtd\b", text, re.I)
                and re.search(r"客户|试点|合作方|\b(?:pilot|customer|client)s?\b", text, re.I))


def public_text(settings):
    count, industry = settings["pilot_count"], settings["industry"]
    if count is not None and industry:
        return f"有 {count} 家试点客户，所属行业为{industry}。"
    if count is not None:
        return f"有 {count} 家试点客户。"
    return f"试点客户所属行业为{industry}。" if industry else ""


def aggregate_policy(question, settings):
    question = pilot_question(question)
    if not settings["version"] or not AGGREGATE.fullmatch(question):
        return None, None
    quantity = any(word in question for word in ("几家", "多少", "数量"))
    sector = "行业" in question
    if not (quantity or sector):
        return None, None
    if (quantity and settings["pilot_count"] is None) or (sector and not settings["industry"]):
        return "handoff", "这项试点信息需要创始人确认。"
    return "quote", public_text({
        "pilot_count": settings["pilot_count"] if quantity else None,
        "industry": settings["industry"] if sector else "",
    })


def save_settings(db, project_id, data):
    if not is_founder(db) or not db.execute("SELECT 1 FROM projects WHERE project_id=?", (project_id,)).fetchone():
        raise ValueError("请选择自己的创业项目。")
    current = pilot_settings(db, project_id)
    if data.get("version") != current["version"]:
        raise ValueError("试点资料已更新，请重新打开项目。")
    count, industry, names = (data.get(k) for k in ("pilot_count", "industry", "customer_names"))
    if count is not None and (type(count) is not int or not 0 <= count <= 1000000):
        raise ValueError("试点数量须为非负整数。")
    if not isinstance(industry, str) or len(industry) > 120 or not isinstance(names, str) or len(names) > 4000:
        raise ValueError("请核对行业和客户名单。")
    names = "\n".join(dict.fromkeys(n.strip() for n in names.splitlines() if n.strip()))
    if mentions(industry, names.splitlines() + private_names(db, project_id)) or re.search(r"公司|集团|有限公司", industry):
        raise ValueError("对外行业中含有公司名，请只填写行业。")
    db.execute("INSERT OR REPLACE INTO pilot_sharing VALUES(?,?,?,?,?)",
               (project_id, count, industry.strip(), names, str(uuid4())))


def request(db, channel, conversation, message, question):
    if channel != "screening":
        receipt_channel, receipt_id = ("discovery", message) if channel == "discovery" else ("invitation", conversation)
        if receipt_channel == "invitation" and not incoming_receipt.get():
            raise ValueError("请从发起本次邀约的工作台提问。")
        if not db.execute("SELECT 1 FROM peer_receipts WHERE channel=? AND context=?", (receipt_channel, receipt_id)).fetchone():
            raise ValueError("客户名授权需要本次对话的回执凭据。请从支持按次授权的工作台重新提问。")
    db.execute("""INSERT OR IGNORE INTO disclosure_requests(id,channel,conversation,message,question)
                  VALUES(?,?,?,?,?)""", (str(uuid4()), channel, conversation, message, question))
    return db.execute("""SELECT * FROM disclosure_requests WHERE channel=? AND conversation=? AND message=?""",
                      (channel, conversation, message)).fetchone()


def invite_policy(db, task, question, *, needs_consent=False):
    if not is_founder(db):
        return None, None
    project = projects.for_task(db, task)
    key = project["id"] if project else None
    if needs_consent or asks_identity(question, private_names(db, key)):
        return "approval", WAITING
    return aggregate_policy(question, pilot_settings(db, key))


def owner_cards(db, inbox):
    if not is_founder(db):
        return []
    invitations = {r["id"]: r for r in inbox}
    cards = []
    project_names = {}
    for row in db.execute("SELECT * FROM disclosure_requests ORDER BY decision IS NULL DESC, rowid DESC"):
        awaiting_delivery = False
        if row["channel"] == "screening":
            target = db.execute("""SELECT peer_name,peer_url,owner_scope,processed_screening_question FROM outgoing.sent
                                   WHERE id=? AND task_id=?""", (row["conversation"], row["message"])).fetchone()
            if not target:
                continue
            peer = target["peer_name"] or target["peer_url"]
            scope = target["owner_scope"] or ""
            project_id = scope[8:] if scope.startswith("project:") else None
            awaiting_delivery = bool(row["decision"] and target["processed_screening_question"] != row["question"])
        elif row["channel"] == "discovery":
            target = db.execute("""SELECT peer_name,scope FROM discovery_questions WHERE direction='in'
                                   AND id=? AND peer_id=?""", (row["message"], row["conversation"])).fetchone()
            if not target:
                continue
            peer, project_id = target["peer_name"], target["scope"].removeprefix("project:")
        else:
            task = invitations.get(row["conversation"])
            if not task or (not row["decision"] and task["state"] != "等待答复"):
                continue
            peer, project_id = task["person"] or "本次邀约的发件人", task["project_id"]
        if not row["decision"] and project_id not in project_names:
            project_names[project_id] = private_names(db, project_id)
        names = [] if row["decision"] else project_names[project_id]
        named = [name for name in names if mentions(row["question"], [name])]
        options = named or names
        guess = re.search(r"是不是|是否是|(?:公司|集团|工厂).{0,12}(?:吗|么)|^是.{1,30}吗", row["question"])
        can_suggest = len(options) == 1 and (named or not guess)
        preview = f"{options[0]}正在参与试点。" if can_suggest else ""
        cards.append(dict(id=row["id"], peer=peer, project_id=project_id, question=row["question"],
                          preview=preview, names=options, decision=row["decision"], reply=row["reply"],
                          awaiting_delivery=awaiting_delivery))
    return cards


def decide(db, key, payload):
    decision = payload.get("decision")
    if decision not in ("approve", "decline") or not is_founder(db):
        raise ValueError("请由创始人在私聊中决定。")
    reply = payload.get("text") if decision == "approve" else DECLINED
    if not isinstance(reply, str) or not reply.strip() or len(reply) > 2000:
        raise ValueError("请先填写本次允许发送的原话。")
    row = db.execute("SELECT * FROM disclosure_requests WHERE id=?", (key,)).fetchone()
    if not row:
        raise ValueError("本机没有这条授权请求。")
    if row["decision"]:
        if (decision, reply) == (row["decision"], row["reply"]):
            return row["conversation"] if row["channel"] == "screening" else None
        raise ValueError("这条授权已经处理。")
    task, msg = row["conversation"], row["message"]
    if row["channel"] == "screening":
        target = db.execute("SELECT owner_scope FROM outgoing.sent WHERE id=? AND task_id=?",
                            (task, msg)).fetchone()
        project_scope = "project:" + payload["project_id"] if payload.get("project_id") else None
        current_scope = target[0] if target and (target[0] or "").startswith("project:") else None
        if not target or current_scope != project_scope:
            raise ValueError("授权范围已变化，请刷新。")
    elif row["channel"] == "discovery":
        target = db.execute("""SELECT q.scope FROM discovery_questions q JOIN discovery_settings s USING(scope)
            WHERE direction='in' AND q.id=? AND q.peer_id=? AND q.question=? AND s.enabled AND s.published""",
            (msg, task, row["question"])).fetchone()
        if not target or target[0] != "project:" + str(payload.get("project_id")):
            raise ValueError("对接范围已变化，请刷新。")
        db.execute("""UPDATE discovery_questions SET source_kind='disclosure',status=?,answer=?
                      WHERE direction='in' AND id=? AND peer_id=?""",
                   ("answered" if decision == "approve" else "declined", reply, msg, task))
    else:
        project = projects.for_task(db, task)
        active = db.execute("SELECT 1 FROM tasks WHERE id=? AND json_extract(status,'$.state')='TASK_STATE_INPUT_REQUIRED'",(task,)).fetchone()
        if not active or (project and project["id"]) != payload.get("project_id"):
            raise ValueError("邀约状态或所属项目已变化，请刷新后重新确认。")
        if row["channel"] == "question":
            changed = db.execute("""UPDATE questions SET author='owner',answer=? WHERE task=? AND id=?
                                    AND question=? AND author='approval'""", (reply, task, msg, row["question"]))
            if changed.rowcount != 1:
                raise ValueError("原问题已变化，请刷新。")
        chat_history.append(db, task, "disclosure:" + key, "agent", reply)
    db.execute("UPDATE disclosure_requests SET decision=?,reply=? WHERE id=?", (decision, reply, key))
    return task if row["channel"] == "screening" else None
