"""本实例可查看的代理会谈。只投影通信记录，不发起邀约或模型请求。"""
import json

import clarifications
from invitation_demo import WAITING


def _sides(local_role, local_name, peer_name):
    if local_role == "founder":
        return {"founder": local_name, "investor": peer_name}
    return {"founder": peer_name, "investor": local_name}


def _invitations(db, config, role):
    # Only explicit financing roles identify a pair. Earlier partner demos also used these tables.
    sources = [
        ("""SELECT s.id, s.peer_name, s.peer_url, s.funding_screening AS founder_sent,
                   s.recipient_scope, s.state=? AS active, c.event, c.speaker, c.text, c.at
            FROM outgoing.sent s JOIN outgoing.sent_chat c ON c.invite=s.id
            WHERE c.speaker IN ('agent','sender_agent') ORDER BY s.rowid DESC,c.seq""", (WAITING,), True),
        ("""SELECT t.id, json_extract(t.history,'$[0].metadata.sender') AS peer_name, NULL AS peer_url,
                   json_extract(t.history,'$[0].metadata.funding_screening') AS founder_sent,
                   json_extract(t.history,'$[0].metadata.recipient_scope') AS recipient_scope,
                   json_extract(t.status,'$.state')='TASK_STATE_INPUT_REQUIRED' AS active,
                   c.event,c.speaker,c.text,c.at
            FROM tasks t JOIN chat_messages c ON c.task=t.id
            WHERE c.speaker IN ('agent','sender_agent') ORDER BY t.rowid DESC,c.seq""", (), False)
    ]
    for query, params, sent in sources:
        rooms = {}
        for row in db.execute(query, params):
            if row["founder_sent"]:
                sender = "founder"
            elif (row["recipient_scope"] or "").startswith("project:"):
                sender = "investor"
            else:
                continue
            receiver = "investor" if sender == "founder" else "founder"
            if role != (sender if sent else receiver):
                continue
            key = ("sent:" if sent else "in:") + row["id"]
            peer_key = row["peer_url"] or (config.peer_url if row["peer_name"] == config.peer_name else "") or key
            room = rooms.setdefault(key, dict(id=key, peer_key=peer_key, source="邀约会谈",
                **_sides(role, config.name, row["peer_name"] or config.peer_name),
                status="会谈中" if row["active"] else "已结束", messages=[]))
            room["messages"].append(dict(event=row["event"], role=sender if row["speaker"] == "sender_agent" else receiver,
                                         text=row["text"], at=row["at"]))
        for room in rooms.values():
            if len({m["role"] for m in room["messages"]}) == 2:
                yield room


def _discovery(db, config, role):
    # Use received A2A replies. Owner-facing drafts and suggested answers are never read.
    found = {}
    for row in db.execute("""
        SELECT m.id,m.scope,m.session,m.peer_id,d.card,q.id AS question_id,q.question,q.answer,q.status
        FROM owner.discovery_matches m JOIN owner.discovery_settings s ON s.scope=m.scope
        JOIN owner.discovery_directory d ON d.id=m.peer_id
        JOIN owner.discovery_questions q ON q.direction='out' AND q.match_id=m.id AND q.session=m.session
        LEFT JOIN owner.projects p ON m.scope='project:' || p.project_id
        WHERE m.visible=1 AND m.ignored=0 AND s.enabled=1 AND json_extract(d.card,'$.active')=1
          AND ((?='investor' AND m.scope='investor' AND json_extract(d.card,'$.kind')='project')
            OR (?='founder' AND p.status='confirmed' AND json_extract(d.card,'$.kind')='investor'))
          AND q.status IN ('answered','waiting_owner','deferred','declined','needs_information')
        ORDER BY m.rowid DESC,q.rowid
    """, (role, role)):
        key = "discovery:" + row["id"] + ":" + row["session"]
        card = json.loads(row["card"])
        room = found.setdefault(key, dict(id=key, peer_key=card.get("url") or card.get("id") or key,
            source="持续发现", messages=[], **_sides(role, config.name, card["name"])))
        if role == "investor":
            room["research_context"] = "card/" + row["peer_id"]
        room["messages"].append(dict(event="question:"+row["question_id"], role=role, text=row["question"], at=None))
        if row["status"] == "answered" and row["answer"]:
            peer_role = "investor" if role == "founder" else "founder"
            room["messages"].append(dict(event="answer:"+row["question_id"], role=peer_role, text=row["answer"], at=None))
        room["status"] = {"answered":"已有答复", "waiting_owner":"等待答复",
                          "deferred":"已暂缓", "declined":"已停止", "needs_information":"待补充"}[row["status"]]
    return found.values()


def conversations(config):
    with clarifications.database(config.data) as db:
        db.execute("ATTACH DATABASE ? AS outgoing", (str(config.data / "outbox.sqlite"),))
        db.execute("BEGIN")
        current = db.execute("SELECT participant_role FROM owner.profile WHERE id=1").fetchone()
        if not current or current[0] not in ("founder", "investor"):
            return []
        rooms = [*_invitations(db, config, current[0]), *_discovery(db, config, current[0])]
    rooms.sort(key=lambda r: (r["status"] in ("会谈中","等待答复"), r["status"] != "已结束",
                              r["messages"][-1]["at"] or ""), reverse=True)
    # Multiple invitations between the same two participants share a seat.
    # Show the highest-ranked actual session, without splicing its transcript with another.
    tables = {}
    for room in rooms:
        tables.setdefault(room.pop("peer_key"), room)
        if len(tables) == 4:
            break
    return list(tables.values())
