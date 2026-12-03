import tempfile
import unittest
import json
import sqlite3
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from openai import APIStatusError, APITimeoutError
import clarifications
import knowledge
from quality_fixtures import inspect_accepted

from partner_web import Instance, workspace
from screening import SKILL


class InvitationScreeningTest(unittest.IsolatedAsyncioTestCase):
    question = "试点客户已经付费了吗？"
    paid = "三家试点客户都已实际付款。"
    body = "我们正在做工业软件试点，希望约一次交流。"

    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        urls = ["http://founder.test", "http://investor.test"]
        self.configs = [Instance(role, "", url, urls[1-i], root/role, token="shared")
                        for i, (role, url) in enumerate(zip(("founder","investor"),urls))]
        self.apps = [workspace(config, 8780+i) for i,config in enumerate(self.configs)]
        client = httpx.AsyncClient
        for app in self.apps:
            await self.enterAsyncContext(app.router.lifespan_context(app))
        self.a, self.b = [await self.enterAsyncContext(client(base_url=url,
            transport=httpx.ASGITransport(app=app),headers={"X-Workspace-Action":"1"}))
            for app,url in zip(self.apps,urls)]
        self.enterContext(patch("invitation_demo.httpx.AsyncClient", side_effect=lambda **kw:
            client(transport=httpx.ASGITransport(app=self.apps[1]), **kw)))
        await self.post(self.a, "role", participant_role="founder")
        await self.post(self.b, "role", participant_role="investor")
        self.mandate = "只见已收到客户付款的项目。"
        await self.post(self.b, "confirm-investor-preference", previous=None, preference=self.mandate, screening_enabled=True)
        self.model = self.enterContext(patch("screening.model_json"))
        self.choose = self.enterContext(patch("clarifications.choose_memory", return_value=None))
        self.enterContext(patch("response_quality.inspect", side_effect=inspect_accepted))

    async def post(self, client, op, **payload):
        response = await client.post("/workspace/"+op, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_project_agent_answers_and_private_review_survives_replay(self):
        self.enterContext(patch("clarifications.model_json", return_value={"scope":"general"}))
        project_id, other = str(uuid4()), str(uuid4())
        with knowledge.connection(self.configs[0].data,write=True) as db:
            for project, content, active in ((project_id,self.paid,0),(other,"其他项目的客户名单",1)):
                db.execute("""INSERT INTO projects(project_id,version,filename,pages,passages,active,status)
                    VALUES(?,?,'BP.pdf',1,?,?,'confirmed')""",
                    (project,str(uuid4()),json.dumps([[1,content]]),active))
        knowledge.remember(self.configs[0].data, "project:"+project_id, "paid", self.question, self.paid, shared=True)
        def choose(question, candidates):
            self.assertEqual(question,self.question)
            self.assertNotIn("其他项目的客户名单",str(candidates))
            return next(c["id"] for c in candidates if c["fact"] == self.paid)
        self.choose.side_effect = choose
        reason = "已收到三家试点客户付款，符合见面条件。"
        self.model.side_effect = [dict(status="mismatch",text="没有客户付款。"),
                                  dict(verdict="missing",question=self.question),
                                  dict(status="fit",text=reason),dict(verdict="supported",quote=self.paid)]
        key = str(uuid4())
        await self.post(self.a, "send", id=key, body=self.body, project_id=project_id)
        await self.post(self.a, "refresh", id=key)
        await self.post(self.a, "send", id=key, body=self.body, project_id=project_id)
        self.assertEqual(self.model.call_count,4)
        self.assertEqual(self.choose.call_count,1)
        reply = self.paid
        self.assertEqual(self.model.call_args.args[1]["项目与对话"],
                         dict(summary=self.body,question=self.question,answer=reply))
        sent = (await self.a.get("/workspace")).json()["sent"][0]
        self.assertNotIn(reason,str(sent))
        self.assertEqual([(m["speaker"],m["text"]) for m in sent["messages"][:2]],
                         [("agent",self.question),("sender_agent",reply)])
        restarted = workspace(self.configs[1],8781)
        async with restarted.router.lifespan_context(restarted), type(self.b)(
            base_url=self.configs[1].public_url, transport=httpx.ASGITransport(app=restarted)
        ) as reader:
            inbox = (await reader.get("/workspace")).json()["inbox"][0]
        self.assertEqual(inbox["screening"],dict(status="fit",reason=reason))
        self.assertEqual(inbox["state"],"等待答复")

    async def test_investor_followup_waits_for_single_use_customer_consent(self):
        project = str(uuid4())
        with knowledge.connection(self.configs[0].data, write=True) as db:
            db.execute("""INSERT INTO projects(project_id,version,filename,pages,passages,active,status)
                          VALUES(?,?,'工厂试点.pdf',1,?,1,'confirmed')""",
                       (project, str(uuid4()), json.dumps([[1, "试点客户是甲公司。"]])))
        await self.post(self.a, "pilot-sharing", id=project, version="", pilot_count=3,
                        industry="制造业", customer_names="甲公司")
        self.model.side_effect = [dict(status="ask", text="哪几家在试点？"),
                                  dict(status="unknown", text="已核对客户，本次仍需确认付款。")]
        invite = str(uuid4())
        await self.post(self.a, "send", id=invite, body=self.body, project_id=project)
        await self.post(self.a, "refresh", id=invite)
        card, = (await self.a.get("/workspace")).json()["disclosure_cards"]
        self.assertEqual((card["preview"], card["peer"]), ("甲公司正在参与试点（BP 第 1 页）。", self.configs[1].public_url))
        self.assertNotIn("甲公司", (await self.b.get("/workspace")).text)
        agreement = dict(id=card["id"], project_id=project, decision="approve", text="甲公司正在试点。")
        await self.post(self.a, "disclosure-decision", **agreement)
        await self.post(self.a, "disclosure-decision", **agreement)
        after = (await self.a.get("/workspace")).json()["disclosure_cards"][0]
        self.assertFalse(after["awaiting_delivery"])
        messages = (await self.b.get("/workspace")).json()["inbox"][0]["messages"]
        self.assertEqual([m["text"] for m in messages if m["speaker"] == "sender_agent"], [agreement["text"]])
        self.assertEqual(knowledge.facts(self.configs[0].data, "project:"+project), [])

    async def test_screening_holds_the_exact_outgoing_reply_when_classification_is_unavailable(self):
        original = "甲厂已支付首期试点费（BP 第 6 页）。"
        question = "最近进展怎么样？"
        self.model.side_effect = [dict(status="ask",text=question), dict(status="unknown",text="已收到答复。")]
        invite = str(uuid4())
        with patch("clarifications.founder_screening_answer", return_value=original), \
             patch("clarifications.model_json", return_value={}):
            await self.post(self.a, "send", id=invite, body=self.body)
            await self.post(self.a, "refresh", id=invite)
        card, = (await self.a.get("/workspace")).json()["disclosure_cards"]
        self.assertEqual(card["proposed_reply"], original)
        self.assertNotIn("甲厂", (await self.b.get("/workspace")).text)
        decision = dict(id=card["id"], project_id=None, decision="approve", text=original)
        await self.post(self.a, "disclosure-decision", **decision)
        await self.post(self.a, "disclosure-decision", **decision)
        messages = (await self.b.get("/workspace")).json()["inbox"][0]["messages"]
        self.assertEqual([m["text"] for m in messages if m["speaker"] == "sender_agent"], [original])

    async def test_customer_reply_cites_each_source_and_only_sends_the_approved_draft(self):
        project, other = str(uuid4()), str(uuid4())
        statement = "甲厂、乙厂、丙厂都已付费。"
        paid = "甲厂已支付首期试点费用。"
        pilot = "乙厂已启动试点。"
        with knowledge.connection(self.configs[0].data, write=True) as db:
            for key, pages, answer in ((project, [[6, paid], [8, pilot]], statement),
                                       (other, [[1, "丙厂已支付货款。"]], "别的项目原话")):
                db.execute("""INSERT INTO projects(project_id,version,filename,pages,passages,active,answer,status)
                              VALUES(?,?,'BP.pdf',8,?,?,?,'confirmed')""",
                           (key, str(uuid4()), json.dumps(pages), int(key == other), answer))
        question = "请逐家说明客户是否付费。"
        self.model.side_effect = [dict(status="ask", text=question), dict(status="unknown", text="已收到逐家答复。")]
        invite = str(uuid4())
        await self.post(self.a, "send", id=invite, body=self.body, project_id=project)
        card, = (await self.a.get("/workspace")).json()["disclosure_cards"]
        target = dict(id=card["id"], project_id=project)
        customers = [
            dict(name="甲厂", bp=dict(page=6, quote=paid, summary="甲厂已付首期试点费")),
            dict(name="乙厂", bp=dict(page=8, quote=pilot, summary="乙厂已启动试点"),
                 founder=dict(quote=statement, summary="乙厂已付费")),
            dict(name="丙厂", founder=dict(quote=statement, summary="丙厂已付费")),
        ]
        def generate(instructions, context, **options):
            self.assertEqual(context["BP逐页原文"], {6: paid, 8: pilot})
            self.assertIn(statement, context["创始人原话"])
            self.assertNotIn("别的项目原话", context["创始人原话"])
            if "逐家依据" in context:
                return {"findings":{"甲厂":"single", "乙厂":"partial", "丙厂":"single"}, "reason":""}
            return {"customers":customers}
        with patch("clarifications.model_json", side_effect=generate):
            preview = await self.post(self.a, "disclosure-draft", **target)
            self.assertEqual(preview["text"], "甲厂已付首期试点费（BP 第 6 页）。\n"
                "乙厂已启动试点（BP 第 8 页）。乙厂已付费（仅创始人自述，BP 未佐证）。\n丙厂已付费（仅创始人自述，BP 未佐证）。")
            self.assertNotIn("甲厂", (await self.b.get("/workspace")).text)
            with knowledge.connection(self.configs[0].data, write=True) as db:
                db.execute("UPDATE projects SET version=? WHERE project_id=?", (str(uuid4()), project))
            decision = dict(target, **preview, decision="approve")
            stale = await self.a.post("/workspace/disclosure-decision", json=decision)
            self.assertEqual(stale.status_code, 400)
            self.assertNotIn("甲厂", (await self.b.get("/workspace")).text)
            preview = await self.post(self.a, "disclosure-draft", **target)
            decision.update(preview)
        await self.post(self.a, "disclosure-decision", **decision)
        await self.post(self.a, "disclosure-decision", **decision)
        messages = (await self.b.get("/workspace")).json()["inbox"][0]["messages"]
        self.assertEqual([m["text"] for m in messages if m["speaker"] == "sender_agent"], [preview["text"]])

    async def test_handoff_reassesses_owner_answers_and_recovers_model_failure(self):
        for answer,status in (("只有免费试用，暂时没有收入。","mismatch"),("我还不清楚。","unknown")):
            with self.subTest(status=status):
                key = str(uuid4())
                check = dict(verdict="supported",quote=answer) if status == "mismatch" else dict(verdict="missing",question=self.question)
                self.model.side_effect = [dict(status="ask",text=self.question),{},dict(status="mismatch",text=answer),check]
                await self.post(self.a, "send", id=key, body=self.body)
                await self.post(self.a, "refresh", id=key)
                sent = next(s for s in (await self.a.get("/workspace")).json()["sent"] if s["id"]==key)
                async def review():
                    inbox = (await self.b.get("/workspace")).json()["inbox"]
                    return next(s["screening"] for s in inbox if s["id"]==sent["task"])
                self.assertEqual((await review())["status"],"ask")
                await self.post(self.a, "chat", id=key, qid=str(uuid4()), reply_to="opening", question=answer)
                self.assertEqual((await review())["status"],"unavailable")
                await self.post(self.b, "retry-invitation-screening", id=sent["task"])
                self.assertEqual((await review())["status"],status)
                self.assertEqual(self.model.call_args.args[1]["项目与对话"]["answer"],answer)
        self.assertEqual(self.choose.call_count,2)

    async def test_failure_causes_survive_retry_and_sync(self):
        def reply(text):
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])

        request = httpx.Request("POST", "https://provider.test")
        responses = [
            APITimeoutError(request),
            APIStatusError("private provider message", response=httpx.Response(429, request=request), body=None),
            reply("private invalid JSON"),
            reply('{"status":"fit","text":"建议见面"}'),
            reply('{"verdict":"unsupported"}'),
            reply('{"status":"ask","text":"试点客户已经付费了吗？"}'),
        ]
        self.model.side_effect = clarifications.model_json
        sdk = self.enterContext(patch("clarifications.model_client"))
        sdk.return_value.__enter__.return_value.chat.completions.create.side_effect = responses
        invite = str(uuid4())
        await self.post(self.a, "send", id=invite, body=self.body)
        record, = (await self.b.get("/workspace")).json()["inbox"]
        task = record["id"]
        for cause in ("超时", "HTTP 429", "有效 JSON", "verdict"):
            self.assertIn(cause, record["screening"]["reason"])
            await self.post(self.b, "retry-invitation-screening", id=task)
            record, = (await self.b.get("/workspace")).json()["inbox"]
        self.assertEqual(record["screening"]["status"], "ask")
        with sqlite3.connect(self.configs[1].data / "inbox.sqlite") as db:
            rows = db.execute("""SELECT stage,kind,detail FROM screening_failures
                                 WHERE context_id=? AND turn_id='opening' ORDER BY id""", (task,)).fetchall()
        self.assertEqual([(s, k) for s, k, _ in rows], [
            ("初筛判断", "timeout"), ("初筛判断", "api_error"),
            ("初筛判断", "invalid_format"), ("核对原文", "invalid_format")])
        await self.post(self.a, "refresh", id=invite)
        sent, = (await self.a.get("/workspace")).json()["sent"]
        for room in (record, sent):
            self.assertEqual([m["text"] for m in room["messages"] if m["speaker"] == "system"],
                             [detail for _, _, detail in rows])
            self.assertNotIn("private", str(room))

    async def test_direct_result_and_disabled_screening(self):
        self.model.side_effect = [dict(status="fit",text="邀约说明了客户实际付款。"),dict(verdict="supported",quote=self.paid)]
        await self.post(self.a, "send", id=str(uuid4()), body=self.paid)
        first = (await self.b.get("/workspace")).json()["inbox"][0]
        self.assertEqual(first["screening"]["status"],"fit")
        self.choose.assert_not_called()
        await self.post(self.b, "confirm-investor-preference", preference=self.mandate, previous=self.mandate,
                        previous_enabled=True,screening_enabled=False)
        with patch("reception.propose",return_value={"action":"handoff","text":"收到邀约。"}):
            await self.post(self.a, "send", id=str(uuid4()), body=self.body)
        inbox = (await self.b.get("/workspace")).json()["inbox"]
        self.assertEqual(len(inbox),2)
        self.assertTrue(all(item["screening"] is None for item in inbox))
        self.assertEqual(self.model.call_count,2)


class ScreeningTest(unittest.IsolatedAsyncioTestCase):
    async def test_card_consent_questions_and_current_mandate(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        founder_url, investor_url = "https://founder.example", "https://lin.example"
        founder = workspace(Instance("创业者", "", founder_url, "", root/"a", token="shared",
                                     investor_endpoints={"demo-lin-yue": investor_url}), 8770)
        investor = workspace(Instance("林玥", "创业者", investor_url, founder_url, root/"b", token="shared"), 8771)
        headers = {"X-Workspace-Action": "1"}
        real_client = httpx.AsyncClient
        remote_transport = httpx.ASGITransport(app=investor)
        async with AsyncExitStack() as stack:
            for app in (founder, investor):
                await stack.enter_async_context(app.router.lifespan_context(app))
            a = await stack.enter_async_context(real_client(base_url=founder_url, headers=headers,
                                                            transport=httpx.ASGITransport(app=founder)))
            b = await stack.enter_async_context(real_client(base_url=investor_url, headers=headers,
                                                            transport=remote_transport))
            stack.enter_context(patch("invitation_demo.httpx.AsyncClient",
                                      side_effect=lambda **kw: real_client(transport=remote_transport, **kw)))
            await a.post("/workspace/role", json={"participant_role": "founder"})
            await b.post("/workspace/role", json={"participant_role": "investor"})
            mandate = "要求完成产线验证"
            pref = {"previous": None, "preference": mandate, "screening_enabled": True}
            self.assertEqual((await b.post("/workspace/confirm-investor-preference", json=pref)).status_code, 200)
            card = (await b.get("/.well-known/agent-card.json")).json()
            self.assertIn(SKILL, [s["id"] for s in card["skills"]])
            self.assertNotIn(mandate, str(card))
            directory = (await a.post("/workspace/investor-directory", json={})).json()["matches"]
            self.assertTrue(directory[0]["can_screen"])
            first = {"id": str(uuid4()), "investor_id": "demo-lin-yue", "summary": "有意向书。"}
            with patch("screening.model_json", return_value={"text": "缺少结论"}):
                result = (await a.post("/workspace/screen", json=first)).json()
                self.assertEqual(result["status"], "unavailable")
                self.assertIn("status", result["text"])
            with sqlite3.connect(root/"b"/"inbox.sqlite") as db:
                self.assertEqual(db.execute("""SELECT channel,kind FROM screening_failures
                    WHERE context_id=?""", (first["id"],)).fetchall(), [("preview","invalid_format")])
            question = {"status": "ask", "text": "完成产线验证了吗？"}
            with patch("screening.model_json", side_effect=[question, {"quote": "并未授权的内容"}]):
                result = await a.post("/workspace/screen", json=first)
                self.assertEqual(result.json(), question)
            with patch("screening.model_json", return_value={"status": "mismatch", "text": "当前要求完成验证。"}) as model:
                result = await a.post("/workspace/screen", json=dict(first, question=question["text"], answer="尚未验证。"))
                self.assertEqual(result.json()["status"], "mismatch")
                self.assertEqual(model.call_args.args[1]["投资偏好"], mandate)
            changed = dict(pref, previous=mandate, preference="有意向书也可以", previous_enabled=True)
            await b.post("/workspace/confirm-investor-preference", json=changed)
            with patch("screening.model_json", side_effect=[question, {"quote": "有意向书。"},
                       {"status": "fit", "text": "意向书符合委托。"}]) as model, \
                 patch("clarifications.model_json", return_value={"scope":"general"}):
                result = await a.post("/workspace/screen", json=dict(first, id=str(uuid4())))
                self.assertEqual(result.json()["quote"], "有意向书。")
                self.assertEqual(result.json()["status"], "fit")
                last = model.call_args.args[1]
                self.assertEqual(last["投资偏好"], changed["preference"])
                self.assertEqual(last["项目与对话"]["answer"], "有意向书。")
            scoped = dict(first, id=str(uuid4()), summary="星河刚刚续约。")
            with patch("screening.model_json", side_effect=[question, {"quote":scoped["summary"]}]) as model, \
                 patch("clarifications.model_json", return_value={"scope":"customer"}):
                result = await a.post("/workspace/screen", json=scoped)
                self.assertEqual(result.json(), dict(question, proposed_reply=scoped["summary"]))
                self.assertEqual(model.call_count, 2)
            self.assertFalse((await a.get("/workspace")).json()["sent"])
            self.assertFalse((await b.get("/workspace")).json()["inbox"])
            await b.post("/workspace/confirm-investor-preference",
                         json=dict(changed, previous=changed["preference"], screening_enabled=False))
            self.assertEqual((await a.post("/workspace/screen", json=first)).status_code, 400)
            self.assertNotIn(SKILL, [s["id"] for s in (await b.get("/.well-known/agent-card.json")).json()["skills"]])
