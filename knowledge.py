"""本地本人的原话、事实版本与适用范围。"""
import hashlib
import json
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import date
from uuid import UUID, uuid4

import business_plan
import projects
import response_quality

_SCHEMA = """
CREATE TABLE IF NOT EXISTS workspace_identity (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), id TEXT NOT NULL, secret TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS knowledge_versions (
    id TEXT NOT NULL, revision INTEGER NOT NULL, scope TEXT NOT NULL, topic TEXT NOT NULL,
    question TEXT NOT NULL, text TEXT NOT NULL, shared INTEGER NOT NULL, expires_on TEXT,
    retracted INTEGER NOT NULL, event_id TEXT NOT NULL, recorded_at TEXT, PRIMARY KEY(id,revision));
CREATE INDEX IF NOT EXISTS knowledge_by_scope ON knowledge_versions(scope,topic);
CREATE VIEW IF NOT EXISTS knowledge_current AS
    SELECT k.* FROM knowledge_versions k WHERE NOT EXISTS (
        SELECT 1 FROM knowledge_versions n WHERE n.id=k.id AND n.revision>k.revision);
CREATE TABLE IF NOT EXISTS knowledge_events (
    scope TEXT NOT NULL, event_id TEXT NOT NULL, input TEXT NOT NULL, fact_id TEXT NOT NULL,
    PRIMARY KEY(scope,event_id));
CREATE TABLE IF NOT EXISTS invitation_fact_grants (
    fact_id TEXT NOT NULL, revision INTEGER NOT NULL, task TEXT NOT NULL,
    PRIMARY KEY(fact_id,revision,task));
CREATE TABLE IF NOT EXISTS knowledge_pending (
    fact_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, due REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS knowledge_derivations (
    parent_id TEXT NOT NULL, child_id TEXT NOT NULL,
    PRIMARY KEY(parent_id,child_id));
"""


@contextmanager
def connection(data, *, write=False):
    db = sqlite3.connect(data / "profile.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def initialize(data):
    data.mkdir(parents=True, exist_ok=True)
    business_plan.initialize(data)
    with connection(data) as db:
        db.executescript(_SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        if "recorded_at" not in {column[1] for column in db.execute("PRAGMA table_info(knowledge_versions)")}:
            db.execute("ALTER TABLE knowledge_versions ADD COLUMN recorded_at TEXT")
        if "qualification" not in {column[1] for column in db.execute("PRAGMA table_info(knowledge_versions)")}:
            db.execute("ALTER TABLE knowledge_versions ADD COLUMN qualification TEXT NOT NULL DEFAULT 'accepted'")
            db.execute("""UPDATE knowledge_versions SET qualification='pending' WHERE (id,revision)
                          IN (SELECT fact_id,revision FROM knowledge_pending)""")
        if "fact_key" not in {column[1] for column in db.execute("PRAGMA table_info(knowledge_versions)")}:
            db.execute("ALTER TABLE knowledge_versions ADD COLUMN fact_key TEXT")
        response_quality.initialize(db)
        db.execute("INSERT OR IGNORE INTO workspace_identity VALUES(1,?,?)",
                   (str(uuid4()), secrets.token_urlsafe(32)))
    from clarifications import database
    with database(data) as db:
        db.execute("BEGIN IMMEDIATE")
        projects.initialize(db)
        if db.execute("SELECT 1 FROM owner.sqlite_master WHERE name='task_scopes'").fetchone():
            # Retain explicit owner assignments. Old investor recipients have no project binding.
            db.execute("""INSERT OR IGNORE INTO invitation_projects(task, project_id)
                          SELECT t.task,p.id FROM owner.task_scopes t
                          JOIN owner.project_names p ON t.scope='project:'||p.id""")
            db.execute("DROP TABLE owner.task_scopes")


def identity(data):
    with connection(data) as db:
        return dict(db.execute("SELECT id,secret FROM workspace_identity").fetchone())


def check_scope(scope):
    if scope in ("investor", "general"):
        return scope
    if isinstance(scope, str):
        if scope.startswith("peer-project:"):
            parts = scope.split(":")
            if len(parts)==3 and all(str(UUID(value))==value for value in parts[1:]):
                return scope
        kind, _, key = scope.partition(":")
        if kind in ("project", "invitation") and str(UUID(key)) == key:
            return scope
    raise ValueError("记忆范围无效。")


def scope_of(db, task):
    key = str(UUID(task))
    project = projects.for_task(db,key)
    return "project:"+project["id"] if project else "invitation:"+key


def task_scope(data, task_id):
    from clarifications import database
    with database(data) as db:
        return scope_of(db, task_id)


def bind_task(data, task_id, scope):
    from clarifications import database
    task = str(UUID(task_id))
    scope = check_scope(scope)
    if not scope.startswith("project:"):
        raise ValueError("正式邀约只能绑定本工作台的具体项目。")
    project_id = scope.removeprefix("project:")
    with database(data) as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM owner.project_names WHERE id=?", (project_id,)).fetchone():
            raise ValueError("本机没有这个项目。")
        db.execute("INSERT OR IGNORE INTO invitation_projects(task,project_id) VALUES(?,?)", (task,project_id))
        if scope_of(db, task) != scope:
            raise ValueError("邀约已绑定其他项目。")


def public_fact(row, *, scope_label=None):
    result = dict(row)
    result["retracted"] = bool(result["retracted"])
    result["shared"] = bool(result["shared"])
    scope = result["scope"]
    if scope == "investor":
        label = "我的投资偏好"
    elif scope == "general":
        label = "通用记忆"
    elif scope.startswith("peer-project:"):
        label = "对方的这个项目"
    elif scope.startswith("project:"):
        label = "该项目"
    else:
        label = "仅本次邀约"
    label = scope_label or label
    from clarifications import today
    expired = bool(result["expires_on"] and result["expires_on"] <= today().isoformat())
    result["state"] = "retracted" if result["retracted"] else ("expired" if expired else "active")
    if result.get("qualification", "accepted") != "accepted" and result["state"] == "active":
        result["state"] = result["qualification"]
    excerpt = result["text"][:100] + ("…" if len(result["text"])>100 else "")
    verb = {"retracted":"已撤回","expired":"已过期","active":"已记住",
            "pending":"已保存，正在检查","rejected":"已保留原话"}[result["state"]]
    result["scope_label"] = label
    result["notice"] = f"{verb}「{excerpt}」（{label}）"
    return result


def checked_text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"请输入 1 至 {limit} 字。")
    return value.strip()


def expiry_for(question, text, value):
    from clarifications import explicit_limits, today
    _, bound = explicit_limits(question + "。" + text, today())
    explicit = re.search(r"(?:有效至|截止到?|截至|失效日期[为是：:]?)\s*(\d{4}-\d{2}-\d{2})", text)
    if explicit:
        try:
            absolute = date.fromisoformat(explicit[1])
            bound = min(bound,absolute) if bound else absolute
        except ValueError:
            pass
    if value:
        value = date.fromisoformat(value)
        if bound and bound < value:
            raise ValueError("有效期超出原话限定的期限。")
        return value.isoformat()
    return bound.isoformat() if bound else None


def write_fact(db, scope, event_id, question, answer, *, topic=None, shared=False,
               expires_on=None, pending=False, historical=False, fact_key=None,
               replaces=None, replaces_revision=None, reviewed=False):
    """Caller holds a write transaction; works with profile.sqlite as main or attached owner."""
    scope = check_scope(scope)
    if scope.startswith("project:") and not db.execute(
            "SELECT 1 FROM projects WHERE project_id=?", (scope.split(":")[1],)).fetchone():
        raise ValueError("本机没有这个项目。")
    event_id = checked_text(event_id, 400)
    if scope.startswith("peer-project:"):
        peer = scope.removeprefix("peer-project:")
        kind, _, request_id = event_id.partition(":")
        request_id = request_id.split(":")[0]
        known = db.execute("SELECT 1 FROM sqlite_master WHERE name='discovery_questions'").fetchone()
        if kind != "discovery" or not known or not db.execute("""
            SELECT 1 FROM discovery_questions WHERE direction='in' AND scope='investor'
            AND id=? AND peer_id=? AND fact_scope=? AND question=?
            AND status IN ('waiting_owner','answered','deferred','declined','needs_information')
        """, (request_id,peer,scope,question)).fetchone():
            raise ValueError("只有已接收的项目提问可以新增这条记忆。")
    text = checked_text(answer, 32000)
    question = checked_text(question, 2000) if question else ""
    if type(shared) is not bool:
        raise ValueError("请核对分享范围。")
    topic = checked_text(topic or question[:200] or text[:200], 200)
    raw = json.dumps([text, question, topic, shared, expires_on], ensure_ascii=False)
    if reviewed:
        raw = json.dumps([text,question,topic,shared,expires_on,fact_key,replaces,replaces_revision],ensure_ascii=False)
    # A chat message's globally qualified task/event key survives project reassignment.
    if ":owner:" in event_id:
        origin = db.execute("SELECT scope FROM knowledge_events WHERE event_id=?", (event_id,)).fetchone()
        if origin:
            scope = origin["scope"]
    event = db.execute("SELECT input,fact_id FROM knowledge_events WHERE scope=? AND event_id=?",
                       (scope,event_id)).fetchone()
    if event:
        if event["input"] != raw:
            raise ValueError("相同来源编号不能替换原话。")
        return public_fact(db.execute("SELECT * FROM knowledge_current WHERE id=?", (event["fact_id"],)).fetchone())
    if not historical:
        expires_on = expiry_for(question, text, expires_on)
    old = db.execute("""SELECT id,revision FROM knowledge_current WHERE scope=? AND topic=? AND qualification='accepted'
                         ORDER BY revision DESC,id LIMIT 1""", (scope,topic)).fetchone()
    if reviewed:
        old = None
        if replaces:
            old = db.execute("SELECT * FROM knowledge_current WHERE id=? AND scope=? AND qualification='accepted' AND NOT retracted",
                             (replaces,scope)).fetchone()
            if not old or old["revision"] != replaces_revision:
                raise ValueError("要更新的事实已变化，请重新核对。")
            if old["fact_key"] not in (None,"other",fact_key):
                raise ValueError("只能更新同一个事实字段。")
        if fact_key and fact_key != "other":
            from clarifications import today
            current = db.execute("""SELECT * FROM knowledge_current WHERE scope=? AND fact_key=? AND NOT retracted
                AND qualification='accepted' AND (expires_on IS NULL OR expires_on>?)""",
                                 (scope,fact_key,today().isoformat())).fetchall()
            if any(item["id"] != replaces for item in current):
                if len(current) == 1 and current[0]["text"] == text:
                    old = current[0]
                else:
                    raise ValueError("这个字段已有事实，请明确要更新哪条记录。")
    if pending:
        old = None
    fact_id, revision = (old["id"], old["revision"]+1) if old else (str(uuid4()),1)
    db.execute("""INSERT INTO knowledge_versions
        (id,revision,scope,topic,question,text,shared,expires_on,retracted,event_id,recorded_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,CASE WHEN ? THEN NULL ELSE strftime('%Y-%m-%dT%H:%M:%fZ','now') END)""",
               (fact_id,revision,scope,topic,question,text,int(shared),expires_on,0,event_id,historical))
    db.execute("INSERT INTO knowledge_events VALUES(?,?,?,?)", (scope,event_id,raw,fact_id))
    if fact_key:
        db.execute("UPDATE knowledge_versions SET fact_key=? WHERE id=? AND revision=?",(fact_key,fact_id,revision))
    db.execute("DELETE FROM knowledge_pending WHERE fact_id=?", (fact_id,))
    if pending:
        db.execute("UPDATE knowledge_versions SET qualification='pending' WHERE id=? AND revision=?", (fact_id, revision))
        db.execute("INSERT INTO knowledge_pending(fact_id,revision) VALUES(?,?)", (fact_id,revision))
    return public_fact(db.execute("SELECT * FROM knowledge_current WHERE id=?", (fact_id,)).fetchone())


def remember(data, scope, event_id, question, answer, *, topic=None, shared=False, expires_on=None):
    with connection(data, write=True) as db:
        return write_fact(db, scope, event_id, question, answer, topic=topic, shared=shared, expires_on=expires_on)


def capture(data, scope, event_id, text, *, question="", shared=False):
    with connection(data, write=True) as db:
        return write_fact(db, scope, event_id, question, text, shared=shared, pending=True)


def current_facts(db, scope, day, *, shared_only=False):
    return [public_fact(r) for r in db.execute("""SELECT * FROM knowledge_current
        WHERE scope IN (?, 'general') AND retracted=0 AND qualification='accepted' AND (expires_on IS NULL OR expires_on>?)
        AND (shared OR NOT ?) ORDER BY (scope=?) DESC,topic,id""",
        (check_scope(scope),day.isoformat(),shared_only,scope))]


def all_memories(data):
    """Owner-only view, including expired/retracted records and unbound legacy invitations."""
    with connection(data) as db:
        labels = {"project:"+row[0]: row[1] for row in db.execute("SELECT id,name FROM project_names")}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='discovery_questions'").fetchone():
            for row in db.execute("""SELECT fact_scope,peer_name FROM discovery_questions
                WHERE direction='in' AND fact_scope LIKE 'peer-project:%' AND peer_name!=''
                ORDER BY rowid"""):
                labels[row[0]] = row[1]
        return [public_fact(row,scope_label=labels.get(row["scope"])) for row in db.execute("""SELECT k.* FROM knowledge_versions k
            JOIN knowledge_current c USING(id,revision) ORDER BY k.rowid DESC""")]


def facts(data, scope, *, shared_only=False):
    from clarifications import today
    with connection(data) as db:
        return current_facts(db, scope, today(), shared_only=shared_only)


_UNSET = object()


def revise(data, fact_id, expected_revision, *, text=None, retract=False, shared=None, expires_on=_UNSET):
    with connection(data, write=True) as db:
        row = db.execute("SELECT * FROM knowledge_current WHERE id=?", (fact_id,)).fetchone()
        if not row or type(expected_revision) is not int or row["revision"] != expected_revision or row["retracted"]:
            raise ValueError("记忆已更新或已撤回，请刷新。")
        new_text = checked_text(text,32000) if text is not None else row["text"]
        if shared is not None and type(shared) is not bool:
            raise ValueError("请核对分享范围。")
        # Keep the original calendar deadline when editing a statement with relative dates.
        old_expiry = row["expires_on"]
        expiry = old_expiry if expires_on is _UNSET else expires_on
        if not retract and (text is not None or expires_on is not _UNSET):
            from clarifications import explicit_limits
            anchor = date(2000,1,1)
            _, old_relative = explicit_limits(row["question"]+"。"+row["text"],anchor)
            _, new_relative = explicit_limits(row["question"]+"。"+new_text,anchor)
            if old_expiry and old_relative and new_relative == old_relative:
                if expiry and date.fromisoformat(expiry) > date.fromisoformat(old_expiry):
                    raise ValueError("有效期超出原话限定的期限。")
                expiry = expiry or old_expiry
            expiry = expiry_for(row["question"], new_text, expiry)
        elif retract:
            expiry = old_expiry
        db.execute("""INSERT INTO knowledge_versions
        (id,revision,scope,topic,question,text,shared,expires_on,retracted,event_id,recorded_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))""",
                   (fact_id,expected_revision+1,row["scope"],row["topic"],row["question"],new_text,
                    row["shared"] if shared is None else shared,expiry,int(retract),"edit:"+str(uuid4())))
        db.execute("DELETE FROM knowledge_pending WHERE fact_id=?", (fact_id,))
        db.execute("UPDATE knowledge_versions SET fact_key=? WHERE id=? AND revision=?",
                   (row["fact_key"],fact_id,expected_revision+1))
        if retract or new_text != row["text"]:
            descendants = db.execute("""WITH RECURSIVE descendants(id) AS (
                SELECT child_id FROM knowledge_derivations WHERE parent_id=?
                UNION SELECT d.child_id FROM knowledge_derivations d JOIN descendants p ON p.id=d.parent_id)
                SELECT k.* FROM knowledge_current k JOIN descendants d ON d.id=k.id WHERE NOT k.retracted""",
                (fact_id,)).fetchall()
            for child in descendants:
                db.execute("""INSERT INTO knowledge_versions
                    (id,revision,scope,topic,question,text,shared,expires_on,retracted,event_id,recorded_at,qualification)
                    VALUES(?,?,?,?,?,?,?,?,1,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'),'accepted')""",
                    (child["id"],child["revision"]+1,child["scope"],child["topic"],child["question"],child["text"],
                     child["shared"],child["expires_on"],"source-changed:"+fact_id))
                db.execute("DELETE FROM knowledge_pending WHERE fact_id=?", (child["id"],))
        if not retract:
            db.execute("""INSERT INTO invitation_fact_grants(fact_id,revision,task)
                SELECT fact_id,?,task FROM invitation_fact_grants WHERE fact_id=? AND revision=?""",
                (expected_revision+1,fact_id,expected_revision))
        if not retract and new_text != row["text"]:
            db.execute("UPDATE knowledge_versions SET qualification='pending' WHERE id=? AND revision=?",
                       (fact_id, expected_revision+1))
            db.execute("INSERT INTO knowledge_pending(fact_id,revision) VALUES(?,?)",
                       (fact_id,expected_revision+1))
        return public_fact(db.execute("SELECT * FROM knowledge_current WHERE id=?", (fact_id,)).fetchone())


def sources(data, scope, *, shared_only=True):
    result = facts(data, scope, shared_only=shared_only)
    if shared_only:
        return result
    with connection(data) as db:
        if scope.startswith("project:"):
            pid = scope.split(":")[1]
            project = db.execute("SELECT * FROM projects WHERE project_id=?", (pid,)).fetchone()
            if project:
                if project["status"] == "confirmed" and project["introduction"]:
                    result.append(dict(id="intro:"+pid, text=project["introduction"], revision=project["revision"]))
                for i,(page,text) in enumerate(json.loads(project["passages"])):
                    result.append(dict(id=f"bp:{project['version']}:{i}", text=text, page=page, revision=project["version"]))
        elif scope == "investor" and db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='investor_memory'").fetchone():
            pref = db.execute("SELECT preference FROM investor_memory WHERE id=1").fetchone()
            if pref and pref[0]:
                result.append(dict(id="investor:preference",text=pref[0],revision=hashlib.sha256(pref[0].encode()).hexdigest()))
    return result


def fingerprint(data, scope, *, shared_only=False):
    rows = [(s["id"],s["revision"],s["text"],s.get("shared"),s.get("expires_on"))
            for s in sources(data,scope,shared_only=shared_only)]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()


def store_reviewed(db, scope, event_id, question, original, result, *, shared=False, expires_on=None):
    """Persist only source-checked facts; return the fact answering the original question."""
    expires_on = expiry_for(question, original, expires_on)
    saved = []
    for index, fact in enumerate(result["facts"]):
        item = write_fact(db, scope, f"{event_id}:{index}", question, fact["quote"],
                          topic=fact["topic"], shared=shared, expires_on=expires_on,reviewed=True,
                          fact_key=fact.get("fact_key","other"),replaces=fact.get("replaces"),
                          replaces_revision=fact.get("replaces_revision"))
        saved.append(item)
    if saved and response_quality.answer_status(result) == "answered":
        matched = next((f for f in saved if f["text"] == result["answer_quote"]), None)
        if matched:
            return saved, matched
        matched = write_fact(db, scope, event_id+":answer", question, result["answer_quote"],
                             topic=question[:200], shared=shared, expires_on=expires_on,reviewed=True)
        return saved, matched
    return saved, None


def process_pending(data, limit=5, *, daily_budget=20000):
    """Only classify due free-form owner messages. Keep raw words even when the model is offline."""
    done = 0
    for _ in range(limit):
        with connection(data, write=True) as db:
            row = db.execute("""SELECT k.*,p.attempts FROM knowledge_pending p JOIN knowledge_current k
                ON k.id=p.fact_id AND k.revision=p.revision WHERE p.attempts<4 AND p.due<=? ORDER BY p.due LIMIT 1""", (time.time(),)).fetchone()
            if not row:
                break
            attempts = row["attempts"] + 1
            db.execute("UPDATE knowledge_pending SET due=?,attempts=? WHERE fact_id=?",
                       (time.time()+min(86400,60*2**min(attempts,10)),attempts,row["id"]))
            previous = [dict(r) for r in db.execute("""SELECT id,topic,text,revision,fact_key FROM knowledge_current
                WHERE scope=? AND retracted=0 AND qualification='accepted' AND id IN (
                    SELECT id FROM knowledge_versions WHERE revision=1 AND rowid < (
                        SELECT rowid FROM knowledge_versions WHERE id=? AND revision=1)) ORDER BY revision DESC,id LIMIT 24""",
                (row["scope"],row["id"]))]
        try:
            result = response_quality.inspect(data, row["scope"], row["question"], row["text"],
                                              previous=previous, daily_budget=daily_budget)
        except (ValueError, RuntimeError):
            continue
        with connection(data, write=True) as db:
            active = db.execute("SELECT 1 FROM knowledge_pending WHERE fact_id=? AND revision=? AND attempts=?",
                                (row["id"],row["revision"],attempts)).fetchone()
            if not active:
                continue
            if (row["fact_key"] and len(result["facts"]) == 1
                    and result["facts"][0].get("fact_key") == row["fact_key"]
                    and result["facts"][0]["quote"] == row["text"]):
                db.execute("UPDATE knowledge_versions SET qualification='accepted',topic=? WHERE id=? AND revision=?",
                           (result["facts"][0]["topic"],row["id"],row["revision"]))
                db.execute("DELETE FROM knowledge_pending WHERE fact_id=?",(row["id"],))
                done += 1
                continue
            # Raw capture remains auditable, but only the reviewed facts enter retrieval.
            db.execute("UPDATE knowledge_versions SET qualification='rejected' WHERE id=? AND revision=?",
                       (row["id"],row["revision"]))
            saved, answer_fact = store_reviewed(db, row["scope"], row["event_id"]+":reviewed", row["question"],
                                     row["text"], result, shared=bool(row["shared"]), expires_on=row["expires_on"])
            if answer_fact and all(f["id"] != answer_fact["id"] for f in saved):
                saved.append(answer_fact)
            db.executemany("INSERT OR IGNORE INTO knowledge_derivations VALUES(?,?)",
                           [(row["id"],fact["id"]) for fact in saved if fact["id"] != row["id"]])
            for fact in saved:
                db.execute("""INSERT OR IGNORE INTO invitation_fact_grants(fact_id,revision,task)
                    SELECT ?,?,task FROM invitation_fact_grants WHERE fact_id=? AND revision=?""",
                           (fact["id"],fact["revision"],row["id"],row["revision"]))
            db.execute("DELETE FROM knowledge_pending WHERE fact_id=?", (row["id"],))
            done += 1
    return done
