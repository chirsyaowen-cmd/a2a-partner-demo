from quality_fixtures import inspect_accepted
import asyncio
import json
import tempfile
import unittest
from contextlib import AsyncExitStack
from datetime import date
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from a2a.types import GetTaskRequest
from a2a.client.errors import A2AClientError
from a2a.utils.errors import A2AError
from invitation_demo import peer_client

import clarifications as qa
import knowledge
import projects
from partner_web import Instance, workspace


class AnswerMemoryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = AsyncExitStack()
        self.addAsyncCleanup(self.stack.aclose)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.recipient = root / "b"
        self.day = date(2026, 12, 2)
        self.stack.enter_context(patch.object(qa, "today", side_effect=lambda: self.day))
        self.stack.enter_context(patch.object(qa, "model_json", side_effect=lambda prompt, data, **kw:
            {"scope":"general"} if "待发原话" in data else {}))
        self.stack.enter_context(patch("response_quality.inspect", side_effect=inspect_accepted))
        apps = {}
        for name, other, path in (("a","b",root/"a"), ("b","a",self.recipient), ("c","b",root/"c")):
            cfg = Instance(name,other,"https://"+name,"https://"+other,path)
            apps[name] = workspace(cfg,8765)
            await self.stack.enter_async_context(apps[name].router.lifespan_context(apps[name]))
        async def dispatch(req):
            return await httpx.ASGITransport(app=apps[req.url.host]).handle_async_request(req)
        transport = httpx.MockTransport(dispatch)
        original = httpx.AsyncClient
        self.client = await self.stack.enter_async_context(original(transport=transport,headers={"X-Workspace-Action":"1"}))
        self.stack.enter_context(patch("invitation_demo.httpx.AsyncClient",
            side_effect=lambda **kwargs: original(transport=transport,**kwargs)))

    async def post(self, side, op, **data):
        res = await self.client.post(f"https://{side}/workspace/{op}",json=data)
        self.assertEqual(res.status_code,200,res.text)
        return res.json()

    async def invite(self, sender="a"):
        key = str(uuid4())
        await self.post(sender,"send",id=key,body="周末一起调板吗？")
        page = (await self.client.get(f"https://{sender}/workspace")).json()
        return key,next(row["task"] for row in page["sent"] if row["id"] == key)

    async def ask(self, key, qid=None, sender="a"):
        qid = qid or str(uuid4())
        await self.post(sender,"ask",id=key,qid=qid,question="每周能投入几天？")
        page = (await self.client.get(f"https://{sender}/workspace")).json()
        row = next(r for r in page["sent"] if r["id"] == key)
        self.assertEqual(row["state"],"等待答复")
        return next(q for q in row["questions"] if q["id"] == qid)

    async def test_uploaded_bp_is_private_even_when_invitation_is_bound(self):
        pdf = (Path(__file__).parent / "fixtures/orchard-bp.pdf").read_bytes()
        upload = "https://b/workspace/bp?name=Orchard.pdf"
        self.assertEqual((await self.client.post(upload, content=pdf)).status_code, 403)
        await self.post("b", "role", participant_role="founder")
        response = await self.client.post(upload, content=pdf)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"filename": "Orchard.pdf", "pages": 2})
        invalid = await self.client.post(upload, content=b"%PDF-broken")
        self.assertEqual(invalid.status_code, 400)
        owner = (await self.client.get("https://b/workspace")).json()
        self.assertEqual(owner["bp"], response.json())
        self.assertNotIn("grape growers", str(owner))
        self.assertIsNone((await self.client.get("https://a/workspace")).json()["bp"])

        fact = "We monitor soil moisture for grape growers."
        def model(instructions, payload):
            records = payload.get("获准记忆", payload.get("可代答记忆", []))
            match = next((r for r in records if r["fact"] == fact), None)
            return {"action": "quote", "id": match["id"]} if match else {}

        key = str(uuid4())
        with patch.object(qa, "model_json", side_effect=model):
            await self.post("a", "send", id=key, body="你的产品帮助种植户做什么？")
            unbound = (await self.client.get("https://a/workspace")).json()["sent"][0]
            self.assertNotIn(fact, unbound["reception"][0]["text"])
            knowledge.bind_task(self.recipient, unbound["task"], "project:"+owner["projects"][0]["project_id"])
            await self.post("a", "ask", id=key, qid=str(uuid4()), question="服务哪些种植户？")
            sent = (await self.client.get("https://a/workspace")).json()["sent"][0]
            self.assertIsNone(sent["questions"][0]["answer"])
            self.assertNotIn(fact, str(sent))
            await self.post("b", "role", participant_role="investor")
            self.assertEqual((await self.client.post(upload, content=pdf)).status_code, 403)
            self.assertIsNone((await self.client.get("https://b/workspace")).json()["bp"])
            self.assertEqual((await self.ask(key))["author"], "handoff")

    async def test_project_assignment_and_bp_share_one_project_id(self):
        await self.post("b", "role", participant_role="founder")
        pdf = (Path(__file__).parent / "fixtures/orchard-bp.pdf").read_bytes()
        upload = "https://b/workspace/bp"
        bp = await self.client.post(upload, params={"name":"果园.pdf"}, content=pdf)
        self.assertEqual(bp.status_code, 200)
        orchard_id = bp.headers["X-Project-Id"]
        _, task = await self.invite()
        orchard = (await self.post("b", "assign-project", id=task, project_id=orchard_id))["project"]
        self.assertEqual(orchard["name"], "果园.pdf")
        tea = (await self.post("b", "assign-project", id=task, name="茶园"))["project"]
        with qa.database(self.recipient) as db:
            self.assertEqual(qa.eligible(db, task, self.day), [])
        snapshot = (await self.client.get("https://b/workspace")).json()
        self.assertCountEqual(snapshot["assignment_projects"], [orchard, tea])
        material = next(p for p in snapshot["projects"] if p["project_id"] == tea["id"])
        bp = await self.client.post(upload, params={"name":"茶园.pdf", "project":tea["id"],
                                    "revision":material["revision"]}, content=pdf)
        self.assertEqual(bp.status_code, 200)
        self.assertEqual(bp.headers["X-Project-Id"], tea["id"])
        await self.post("b", "assign-project", id=task, project_id=orchard_id)
        with qa.database(self.recipient) as db:
            sources = qa.eligible(db, task, self.day)
            self.assertEqual(sources, [])

    async def test_single_question_customer_disclosure(self):
        await self.post("b","role",participant_role="founder")
        first, task = await self.invite()
        project = (await self.post("b","assign-project",id=task,name="工厂质检"))["project"]["id"]
        # A private mixed passage supplies the proposed name, never the external answer.
        with qa.database(self.recipient) as db:
            db.execute("UPDATE projects SET passages=? WHERE project_id=?",
                       ('[[1,"有3家制造业试点，其中一家是甲公司。"]]',project))
        await self.post("b","pilot-sharing",id=project,version="",pilot_count=3,industry="制造业",customer_names="")
        await self.post("a","ask",id=first,qid=str(uuid4()),question="有几家试点？是什么行业？")
        sent = (await self.client.get("https://a/workspace")).json()["sent"][0]
        self.assertEqual(sent["questions"][0]["answer"],"有 3 家试点客户，所属行业为制造业。")
        qid = str(uuid4())
        question = dict(id=first,qid=qid,question="具体是哪家公司？")
        await self.post("a","ask",**question)
        await self.post("a","ask",**question)
        owner = (await self.client.get("https://b/workspace")).json()
        card, = owner["disclosure_cards"]
        self.assertEqual((card["peer"],card["preview"]),("a","甲公司正在参与试点（BP 第 1 页）。"))
        self.assertNotIn("甲公司",(await self.client.get("https://a/workspace")).text)
        self.assertEqual((await self.client.post("https://b/workspace/answer",
            json=dict(id=task,qid=qid,answer="甲公司"))).status_code,400)
        consent = dict(id=card["id"],project_id=project,decision="approve",text="本次可确认甲公司参加试点。")
        other, second_task = await self.invite(sender="c")
        await self.post("b","assign-project",id=second_task,project_id=project)
        await self.post("c","ask",id=other,qid=str(uuid4()),question="试点客户叫什么？")
        await self.post("b","disclosure-decision",**consent)
        await self.post("b","disclosure-decision",**consent)
        for side, key in (("a",first),("c",other)):
            await self.post(side,"refresh",id=key)
        sent = (await self.client.get("https://a/workspace")).json()["sent"][0]
        self.assertEqual(sent["questions"][-1]["answer"],consent["text"])
        self.assertEqual(sum(m["text"]==consent["text"] for m in sent["messages"]),1)
        for receipt in (None,"c"*64):
            async with peer_client("https://b",receipt=receipt) as (_, client):
                with self.assertRaises((A2AClientError,A2AError)):
                    await client.get_task(GetTaskRequest(id=task))
        self.assertNotIn("甲公司",(await self.client.get("https://c/workspace")).text)
        other_card, = [c for c in (await self.client.get("https://b/workspace")).json()["disclosure_cards"] if c["peer"]=="c"]
        await self.post("b","disclosure-decision",id=other_card["id"],project_id=project,decision="decline")
        await self.post("c","refresh",id=other)
        sent = (await self.client.get("https://c/workspace")).json()["sent"][0]
        self.assertEqual(sent["questions"][-1]["answer"],"客户名称暂不方便分享。")
        self.assertNotIn("甲公司",str(sent))
        self.assertEqual(knowledge.facts(self.recipient,"project:"+project),[])
        await self.post("a","ask",id=first,qid=str(uuid4()),question="是不是甲公司？")
        latest = (await self.client.get("https://a/workspace")).json()["sent"][0]["questions"][-1]
        self.assertEqual((latest["author"],latest["answer"]),("approval",None))

    async def test_pilot_disclosure_questions_in_investor_chat(self):
        await self.post("b", "role", participant_role="founder")
        invite, task = await self.invite()
        project = (await self.post("b", "assign-project", id=task, name="制造业试点"))["project"]["id"]
        await self.post("b", "pilot-sharing", id=project, version="", pilot_count=3,
                        industry="制造业", customer_names="甲公司")
        fixture = Path(__file__).parent / "fixtures" / "customer_disclosure.json"
        for case in json.loads(fixture.read_text(encoding="utf-8")):
            with self.subTest(question=case["question"]):
                qid = str(uuid4())
                await self.post("a", "ask", id=invite, qid=qid, question=case["question"])
                sent = (await self.client.get("https://a/workspace")).json()["sent"][0]
                question = next(q for q in sent["questions"] if q["id"] == qid)
                owner = (await self.client.get("https://b/workspace")).json()
                cards = [card for card in owner["disclosure_cards"] if card["question"] == case["question"]]
                if "reply" in case:
                    self.assertEqual((question["author"], question["answer"]), ("agent", case["reply"]))
                    self.assertEqual(cards, [])
                else:
                    self.assertEqual((question["author"], question["answer"]), ("approval", None))
                    self.assertEqual([(c["peer"], c["preview"]) for c in cards], [("a", case["preview"])])
                # Investors may type a guessed name themselves. Only inspect outgoing replies.
                for message in sent["messages"]:
                    if message["speaker"] != "sender":
                        self.assertNotIn("甲公司", message["text"])
                        self.assertNotIn("乙公司", message["text"])

    async def test_conflicting_decisions_send_only_the_winning_reply(self):
        await self.post("b", "role", participant_role="founder")
        invite, task = await self.invite()
        project = (await self.post("b", "assign-project", id=task, name="设备试点"))["project"]["id"]
        question = "试点客户叫什么？"
        await self.post("a", "ask", id=invite, qid=str(uuid4()), question=question)
        owner = (await self.client.get("https://b/workspace")).json()
        card, = owner["disclosure_cards"]
        decisions = [dict(id=card["id"], project_id=project, decision=choice, text="仅向本次提问披露甲公司。")
                     for choice in ("approve", "decline")]
        url = "https://b/workspace/disclosure-decision"
        results = await asyncio.gather(*(self.client.post(url, json=d) for d in decisions))
        self.assertCountEqual([r.status_code for r in results], [200, 400])
        winner = next(d for d, r in zip(decisions, results) if r.status_code == 200)
        expected = winner["text"] if winner["decision"] == "approve" else "客户名称暂不方便分享。"
        await self.post("b", "disclosure-decision", **winner)
        await self.post("a", "refresh", id=invite)
        row = (await self.client.get("https://a/workspace")).json()["sent"][0]
        self.assertEqual(row["questions"][-1]["answer"], expected)
        self.assertEqual([m["text"] for m in row["messages"] if m["event"].startswith("disclosure:")], [expected])

    async def test_outgoing_customer_quote_is_approved_for_one_recipient_only(self):
        await self.post("b", "role", participant_role="founder")
        first, task = await self.invite()
        second, other_task = await self.invite("c")
        project = (await self.post("b","assign-project",id=task,name="质检"))["project"]["id"]
        await self.post("b","assign-project",id=other_task,project_id=project)
        await self.post("b","pilot-sharing",id=project,version="",pilot_count=1,industry="制造业",customer_names="甲厂")
        original = "甲厂已支付首期试点费（BP 第 6 页）。"
        knowledge.remember(self.recipient, "project:"+project, "payment", "近况", original, shared=True)
        with patch.object(qa, "choose_memory", side_effect=lambda q, items: next(i["id"] for i in items if i["fact"] == original)):
            for sender, key in (("a",first), ("c",second)):
                question = dict(id=key,qid=str(uuid4()),question="最近进展怎么样？")
                await self.post(sender,"ask",**question)
                await self.post(sender,"ask",**question)
                self.assertNotIn("甲厂",(await self.client.get(f"https://{sender}/workspace")).text)
        cards = (await self.client.get("https://b/workspace")).json()["disclosure_cards"]
        self.assertEqual(len(cards), 2)
        self.assertEqual({(card["peer"],card["proposed_reply"]) for card in cards}, {("a",original),("c",original)})
        approved = "甲厂已支付首期试点费。"
        for card in cards:
            decision = dict(id=card["id"], project_id=project, decision="approve", text=approved)
            if card["peer"] == "c":
                decision["decision"] = "decline"
            await self.post("b","disclosure-decision",**decision)
            await self.post("b","disclosure-decision",**decision)
        for sender, key in (("a",first), ("c",second)):
            await self.post(sender, "refresh", id=key)
            sent = (await self.client.get(f"https://{sender}/workspace")).json()["sent"][0]
            self.assertNotIn(original, str(sent))
            self.assertEqual(sent["questions"][-1]["answer"], approved if sender == "a" else "客户名称暂不方便分享。")

    async def test_reception_holds_unlisted_customer_then_resumes_the_approved_question(self):
        await self.post("b","role",participant_role="founder")
        text = "星河已经续约，你想看试点数据吗？"
        with patch("reception.propose",return_value={"action":"ask","text":text}), \
             patch.object(qa,"model_json",return_value={"scope":"customer"}) as classify:
            key = str(uuid4())
            await self.post("a","send",id=key,body="最近进展怎么样？")
            self.assertEqual(classify.call_args.args[1]["待发原话"], text)
        self.assertNotIn("星河",(await self.client.get("https://a/workspace")).text)
        card, = (await self.client.get("https://b/workspace")).json()["disclosure_cards"]
        self.assertEqual((card["peer"], card["preview"]), ("a", text))
        await self.post("b","disclosure-decision",id=card["id"],project_id=None,decision="approve",text=text)
        await self.post("a","refresh",id=key)
        sent = (await self.client.get("https://a/workspace")).json()["sent"][0]
        self.assertEqual((sent["reception"][0]["kind"], sent["reception"][0]["text"]), ("ask",text))
        self.assertEqual([m["text"] for m in sent["messages"] if "星河" in m["text"]], [text])

    async def test_indirect_question_and_withdrawn_aggregate(self):
        await self.post("b","role",participant_role="founder")
        invite, task = await self.invite()
        project = (await self.post("b","assign-project",id=task,name="试点项目"))["project"]["id"]
        await self.post("b","pilot-sharing",id=project,version="",pilot_count=None,industry="制造业",customer_names="甲公司")
        await self.post("a","ask",id=invite,qid=str(uuid4()),question="试点客户数量？")
        with patch.object(qa,"model_json",return_value={"action":"customer_consent"}):
            await self.post("a","ask",id=invite,qid=str(uuid4()),question="方便举个能写进会谈纪要的例子吗？")
        questions = (await self.client.get("https://a/workspace")).json()["sent"][0]["questions"]
        self.assertEqual([q["author"] for q in questions],["handoff","approval"])
        self.assertTrue(all(q["answer"] is None for q in questions))
        card, = (await self.client.get("https://b/workspace")).json()["disclosure_cards"]
        self.assertEqual(card["preview"],"甲公司正在参与试点（创始人自述）。")

    async def test_opening_unknown_customer_and_stale_project(self):
        await self.post("b","role",participant_role="founder")
        key = str(uuid4())
        await self.post("a","send",id=key,body="你们在跟哪家公司试点？")
        snapshot = (await self.client.get("https://b/workspace")).json()
        card, = snapshot["disclosure_cards"]
        self.assertFalse(card["preview"])
        task = snapshot["inbox"][0]["id"]
        project = (await self.post("b","assign-project",id=task,name="试点"))["project"]["id"]
        consent = dict(id=card["id"],project_id=None,decision="approve",text="项目试点客户是乙集团。")
        stale = await self.client.post("https://b/workspace/disclosure-decision",json=consent)
        self.assertEqual(stale.status_code,400)
        await self.post("b","disclosure-decision",**dict(consent,project_id=project))
        await self.post("a","refresh",id=key)
        sent = (await self.client.get("https://a/workspace")).json()["sent"][0]
        self.assertEqual(sent["messages"][-1]["text"],consent["text"])

    async def test_consent_owner_handoff_scope_and_expiry(self):
        key, task = await self.invite()
        project = (await self.post("b", "assign-project", id=task, name="果园传感器"))["project"]
        first = await self.ask(key)
        self.assertEqual(first["author"],"handoff")
        self.assertEqual(await self.ask(key, first["id"]),first)
        self.assertEqual(len(qa.thread(self.recipient,task)),1)
        msg = "这个项目，这两个月每周只能投入一天。"
        fields = dict(id=task,qid=first["id"],answer=msg)
        draft = (await self.post("b","prepare-memory",**fields))["draft"]
        self.assertEqual((draft["scope"],draft["expires_on"]),("project","2027-02-02"))
        self.assertEqual(draft["project_id"], project["id"])
        bad = await self.client.post("https://b/workspace/answer",json={**fields,"memory":{**draft,"scope":"general"}})
        self.assertEqual(bad.status_code,400)
        await self.post("b","answer",**fields,memory=draft)
        await self.post("b","answer",**fields,memory=draft)
        await self.post("a","refresh",id=key)
        page = (await self.client.get("https://a/workspace")).json()
        answer = page["sent"][0]["questions"][0]
        self.assertEqual((answer["answer"], answer["author"]),(msg,"owner"))
        self.assertNotIn("consent",answer)
        self.day = date(2027,2,1)
        with patch.object(qa,"choose_memory",side_effect=lambda q,m: m[0]["id"] if m else None):
            reused = await self.ask(key)
            self.assertEqual(reused["author"],"agent")
            other, other_task = await self.invite(sender="c")
            self.assertEqual((await self.ask(other, sender="c"))["author"], "handoff")
            await self.post("b", "assign-project", id=other_task, name="另一项目")
            self.assertEqual((await self.ask(other, sender="c"))["author"], "handoff")
            await self.post("b", "assign-project", id=other_task, project_id=project["id"])
            shared = await self.ask(other, sender="c")
            self.assertEqual((shared["author"], shared["answer"]), ("agent", reused["answer"]))
            owner = (await self.client.get("https://b/workspace")).json()
            self.assertEqual({(r["person"], r["project_id"]) for r in owner["inbox"]},
                             {("a", project["id"]), ("c", project["id"])})
            peer = (await self.client.get("https://c/workspace")).json()
            self.assertEqual(peer["projects"], [])
            self.assertNotIn("果园传感器", str(peer))
            self.day = date(2027,2,2)
            self.assertEqual((await self.ask(other, sender="c"))["author"],"handoff")
        self.assertEqual(qa.thread(self.recipient,task)[0]["answer"],msg)

    async def test_first_message_has_a_model_reply_and_sender_can_answer(self):
        key = str(uuid4())
        with patch("reception.propose", side_effect=[
            {"action":"ask","text":"你想一起玩什么？"},
            {"action":"handoff","text":"周六打羽毛球的安排我已转给本人。"},
        ]) as model:
            await self.post("a","send",id=key,body="想和你一起玩")
            await self.post("a","send",id=key,body="想和你一起玩")
            sent = (await self.client.get("https://a/workspace")).json()["sent"][0]
            self.assertEqual(sent["reception"][0]["text"],"你想一起玩什么？")
            self.assertEqual(model.call_args.args[1],"想和你一起玩")
            payload = dict(id=key,qid=str(uuid4()),question="周六打羽毛球",reply_to="opening")
            await self.post("a","chat",**payload)
            await self.post("a","chat",**payload)
            inbox = (await self.client.get("https://b/workspace")).json()["inbox"][0]
            self.assertEqual([t["kind"] for t in inbox["reception"]],["ask","handoff"])
            self.assertEqual(model.call_count,2)
            self.assertEqual(inbox["state"],"等待答复")

    async def test_reassignment_rechecks_draft_and_inflight_quote(self):
        key, task = await self.invite()
        q = await self.ask(key)
        fields = dict(id=task, qid=q["id"], answer="本项目每周一天。")
        first = (await self.post("b", "assign-project", id=task, name="果园"))["project"]
        draft = (await self.post("b", "prepare-memory", **fields))["draft"]
        draft["no_expiry"] = True
        second = (await self.post("b", "assign-project", id=task, name="茶园"))["project"]
        stale = await self.client.post("https://b/workspace/answer", json={**fields, "memory":draft})
        self.assertEqual(stale.status_code, 400)
        self.assertEqual(qa.thread(self.recipient, task)[0]["author"], "handoff")
        await self.post("b", "assign-project", id=task, project_id=first["id"])
        await self.post("b", "answer", **fields, memory=draft)

        def change_project(question, candidates):
            self.assertEqual([m["fact"] for m in candidates], [fields["answer"]])
            with qa.database(self.recipient) as db:
                projects.assign(db, task, {"project_id": second["id"]})
            return candidates[0]["id"]
        with patch.object(qa, "choose_memory", side_effect=change_project):
            self.assertEqual((await self.ask(key))["author"], "handoff")
        qa.initialize(self.recipient)
        with qa.database(self.recipient) as db:
            self.assertEqual(projects.for_task(db, task), second)
            self.assertEqual(qa.eligible(db, task, self.day), [])
            projects.assign(db, task, {"project_id": first["id"]})
            self.assertEqual([m["fact"] for m in qa.eligible(db, task, self.day)], [fields["answer"]])

    async def test_upgrade_keeps_old_consent_within_original_invitation(self):
        _, task = await self.invite()
        _, other = await self.invite(sender="c")
        with qa.database(self.recipient) as db:
            db.execute("DROP TABLE answer_memory")
            db.execute("""CREATE TABLE answer_memory (id TEXT PRIMARY KEY, project TEXT, topic TEXT,
                question TEXT, fact TEXT, expires_on TEXT, UNIQUE(project,topic))""")
            db.executemany("INSERT INTO answer_memory VALUES(?,?,?,?,?,?)", [
                ("legacy", task, "设备", "什么设备？", "仅这次借一台设备", None),
                ("shared", "", "地点", "在哪？", "杭州", None)])
            db.execute("""INSERT INTO questions(task,id,question,answer,author,consent)
                VALUES(?,?,'什么设备？','仅这次借一台设备','owner','{"scope":"project","fact":"仅这次借一台设备"}')""",
                (task, str(uuid4())))
        qa.initialize(self.recipient)
        qa.initialize(self.recipient)
        project = (await self.post("b", "assign-project", id=task, name="果园"))["project"]
        await self.post("b", "assign-project", id=other, project_id=project["id"])
        with qa.database(self.recipient) as db:
            self.assertEqual([m["fact"] for m in qa.eligible(db, task, self.day)], ["仅这次借一台设备", "杭州"])
            self.assertEqual([m["fact"] for m in qa.eligible(db, other, self.day)], ["杭州"])
        self.assertEqual(qa.thread(self.recipient, task, owner_view=True)[0]["memory"]["scope"], "invitation")

    async def test_unavailable_model_is_visible_and_original_invitation_can_retry(self):
        key = str(uuid4())
        await self.post("a","send",id=key,body="想和你一起玩")
        old = (await self.client.get("https://a/workspace")).json()["sent"][0]
        self.assertEqual(old["reception"][0]["kind"],"unavailable")
        with patch("reception.propose", return_value={"action":"ask","text":"想玩什么？"}):
            await self.post("a","opening",id=key)
        new = (await self.client.get("https://a/workspace")).json()["sent"][0]
        self.assertEqual(new["task"],old["task"])
        self.assertEqual([(t["id"],t["kind"]) for t in new["reception"]],[("opening","ask")])

    async def test_group_chat_keeps_person_agent_and_owner_messages_in_order(self):
        key, task = await self.invite()
        q = await self.ask(key)
        msg = dict(id=task, qid=str(uuid4()), body="你好，我是本人。")
        await self.post("b", "say", **msg)
        await self.post("b", "say", **msg)
        await self.post("b", "answer", id=task, qid=q["id"], answer="周末一天")
        await self.post("a", "refresh", id=key)
        a = (await self.client.get("https://a/workspace")).json()["sent"][0]["messages"]
        b = (await self.client.get("https://b/workspace")).json()["inbox"][0]["messages"]
        self.assertEqual(a,b)
        self.assertEqual([(r["speaker"], r["text"]) for r in b[-4:]], [
            ("sender","每周能投入几天？"), ("agent","这个问题需要本人确认，我已帮你转达。"),
            ("owner","你好，我是本人。"), ("owner","周末一天")])
        self.assertTrue(all("consent" not in r for r in a))
        await self.post("b","reply",id=task,choice="拒绝")
        fail = await self.client.post("https://b/workspace/say",json={**msg,"qid":str(uuid4())})
        self.assertEqual(fail.status_code,400)

    def test_end_of_month_counts_calendar_months(self):
        self.assertEqual(qa.explicit_limits("这两个月每周一天", date(2026,12,31))[1], date(2027,2,28))
        self.assertEqual(qa.explicit_limits("未来十二个月", date(2026,12,2))[1], date(2027,12,2))

    async def test_automatic_memory_and_expiry_while_model_is_thinking(self):
        key,task = await self.invite()
        q = await self.ask(key)
        await self.post("b","answer",id=task,qid=q["id"],answer="每周一天")
        with qa.database(self.recipient) as db:
            self.assertEqual([record["fact"] for record in qa.eligible(db,task,self.day)], ["每周一天"])
        second = await self.ask(key)
        await self.post("b","answer",id=task,qid=second["id"],answer="每周一天",
            memory=dict(topic="合作时间",fact="每周一天",scope="general",expires_on="2026-12-03"))
        other,_ = await self.invite()
        with patch.object(qa,"choose_memory",side_effect=lambda q,m: m[0]["id"]):
            self.assertEqual((await self.ask(other))["author"],"agent")
        def midnight(q, candidates):
            self.assertEqual(len(candidates),1)
            self.day = date(2026,12,3)
            return candidates[0]["id"]
        with patch.object(qa,"choose_memory",side_effect=midnight):
            self.assertEqual((await self.ask(other))["author"],"handoff")

    async def test_owner_answer_history_survives_three_rounds_and_restart(self):
        key,task = await self.invite()
        q = await self.ask(key)
        seen = []
        def inspect(data,scope,question,original,**kwargs):
            seen.append(original)
            return dict(coverage="partial",clarity="clear",intent="answering",facts=[],
                        answer_quote="",missing=["其余信息"],followup="方便补充其余信息吗？")
        with patch("response_quality.inspect",side_effect=inspect):
            await self.post("b","answer",id=task,qid=q["id"],answer="工作日在上海")
            await self.post("b","answer",id=task,qid=q["id"],answer="周末在杭州")
            qa.initialize(self.recipient)
            await self.post("b","answer",id=task,qid=q["id"],answer="周末能投入一天")
        self.assertEqual(seen[-1],"工作日在上海\n周末在杭州\n周末能投入一天")

    async def test_migrated_project_grant_survives_edit_and_stays_in_its_project(self):
        _,task = await self.invite()
        _,other = await self.invite(sender="c")
        project = (await self.post("b","assign-project",id=task,name="茶园"))["project"]
        await self.post("b","assign-project",id=other,project_id=project["id"])
        with qa.database(self.recipient) as db:
            db.execute("""INSERT INTO answer_memory(id,scope,scope_id,topic,question,fact,expires_on)
                VALUES('v15','project',?,'客户','客户是谁？','两家茶厂',NULL)""",(project["id"],))
        qa.initialize(self.recipient)
        qa.initialize(self.recipient)
        [record] = knowledge.all_memories(self.recipient)
        self.assertEqual((record["scope_label"],record["recorded_at"]),("茶园",None))
        self.assertEqual(knowledge.sources(self.recipient,record["scope"]),[])
        with qa.database(self.recipient) as db:
            self.assertEqual([r["fact"] for r in qa.eligible(db,other,self.day)],["两家茶厂"])
        edited = knowledge.revise(self.recipient,record["id"],record["revision"],text="三家茶厂")
        knowledge.process_pending(self.recipient)
        await self.post("b","assign-project",id=task,name="果园")
        with qa.database(self.recipient) as db:
            self.assertEqual(qa.eligible(db,task,self.day),[])
            self.assertEqual([r["fact"] for r in qa.eligible(db,other,self.day)],["三家茶厂"])
        knowledge.revise(self.recipient,record["id"],edited["revision"],retract=True)
        with qa.database(self.recipient) as db:
            self.assertEqual(qa.eligible(db,other,self.day),[])

    async def test_owner_chat_retry_after_reassignment_keeps_original_scope(self):
        _,task = await self.invite()
        first = (await self.post("b","assign-project",id=task,name="甲项目"))["project"]
        message = dict(id=task,qid=str(uuid4()),body="本项目只接触天使投资人")
        await self.post("b","say",**message)
        await self.post("b","assign-project",id=task,name="乙项目")
        await self.post("b","say",**message)
        saved = knowledge.all_memories(self.recipient)
        self.assertTrue(saved)
        self.assertTrue(all(r["scope"] == "project:"+first["id"] for r in saved))
        self.assertTrue(any(r["text"] == message["body"] for r in saved))
