import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

import directory
import discovery
from partner_web import Instance, workspace
from shortlists import FUNDRAISE, PAID, PILOT, TRIAL


class ShortlistsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.directory = directory.create_app(self.root/"directory")
        real_client = httpx.AsyncClient

        directory_app = self.directory

        class DirectoryClient(real_client):
            def __init__(self, **kwargs):
                super().__init__(transport=httpx.ASGITransport(app=directory_app), **kwargs)

        patcher = patch.object(discovery.httpx, "AsyncClient", DirectoryClient)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.clients, self.services = {}, {}
        for name in ("founder", "first", "second", "late", "unknown"):
            cfg = Instance(name, "", f"http://{name}.test", "", self.root/name, directory_url="http://directory.test")
            app = workspace(cfg, 8770)
            self.services[name] = app.state.discovery
            self.clients[name] = real_client(transport=httpx.ASGITransport(app=app), base_url=cfg.public_url,
                                             headers={"X-Workspace-Action":"1"})
            self.addAsyncCleanup(self.clients[name].aclose)
            await self.post(name, "role", participant_role="founder" if name == "founder" else "investor")
        for name, stage, help_ in [("first", "种子轮", "引荐工厂试点客户"), ("second", "种子轮", FUNDRAISE),
                                   ("late", "成长期", PILOT), ("unknown", "", PILOT)]:
            await self.post(name, "discovery-configure", scope="investor", published=True,
                            summary="公开资料", fields={"stages":[stage] if stage else [], "sectors":["工业 AI"], "support":[help_]})
            await self.services[name].tick()
        self.projects = []
        for title, summary, progress in [("质检", "已有两家工厂付费。", []), ("排产", "计划让工厂付费。", [TRIAL])]:
            project = str(uuid4())
            scope = "project:"+project
            self.projects.append(scope)
            with sqlite3.connect(self.root/"founder"/"profile.sqlite") as db:
                db.execute("""INSERT INTO projects(project_id,version,filename,pages,passages,active,introduction,status)
                              VALUES(?,?,'BP.pdf',1,'[]',0,?,'confirmed')""", (project,str(uuid4()),summary))
            await self.post("founder", "discovery-configure", scope=scope, published=True,
                            fields={"stages":["种子轮"], "sectors":["工业 AI"]}, project_info={"title":title,"progress":progress})
        await self.services["founder"].tick()
        await self.services["first"].tick()

    async def post(self, name, op, **payload):
        res = await self.clients[name].post("/workspace/"+op, json=payload)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    async def test_private_chat_edits_both_sides_and_keeps_unchanged_conditions(self):
        import discovery_store
        import model_usage

        def model(data, purpose, instructions, payload, **kwargs):
            if purpose == "私聊修改筛选条件":
                text = payload["本人原话"]
                if "再说清楚" in text:
                    return dict(action="clarify", question="你指的是投资经验，还是工厂引荐？")
                if "种子轮不变" in text:
                    return dict(action="edit", prefer=[PILOT])
                if "工厂付费" in text:
                    return dict(action="edit", prefer=[PAID])
                return dict(action="edit", require=["只投种子轮"], prefer=[FUNDRAISE])
            self.assertEqual(purpose, "discovery-match")
            rules = payload["私聊条件"]
            tags = payload["对方明确条件"]
            if "种子轮" not in tags.get("融资阶段", []):
                return dict(status="mismatch", reason="对方没有确认投种子轮。")
            sources = {PILOT: "引荐工厂试点客户" if "引荐工厂试点客户" in tags.get("资源支持", []) else "",
                       FUNDRAISE: FUNDRAISE if FUNDRAISE in tags.get("资源支持", []) else "",
                       PAID: "已有两家工厂付费。" if "两家工厂付费" in payload["项目或投资人公开摘要"] else ""}
            return dict(status="fit", reason="融资阶段相符。", priority_quotes=[sources[v] for v in rules["priorities"]])

        async def turn(name, scope, text, key=None):
            return await self.post(name, "owner-chat", scope=scope, id=key or str(uuid4()), body=text)

        async def messages(name, scope):
            snapshot = (await self.clients[name].get("/workspace")).json()
            return next(room["messages"] for room in snapshot["recommendations"] if room["scope"] == scope)

        scope = self.projects[0]
        with patch.object(model_usage, "ask", side_effect=model):
            await turn("founder", scope, "只找种子轮，先考虑能帮我找下一轮融资的")
            await self.services["founder"].tick()
            self.assertIn("1. second", (await messages("founder", scope))[-1]["text"])
            key = str(uuid4())
            text = "种子轮不变，现在最需要有人帮我对接工厂试点"
            await turn("founder", scope, text, key)
            await self.services["founder"].tick()
            await turn("founder", scope, text, key)
            rows = await messages("founder", scope)
            self.assertEqual([m["text"] for m in rows if m["speaker"] == "owner"].count(text), 1)
            self.assertIn("只投种子轮", rows[-2]["text"])
            self.assertIn("1. first", rows[-1]["text"])
            self.assertIn("引荐工厂试点客户", rows[-1]["text"])
            self.assertNotIn("late", rows[-1]["text"])
            await turn("first", "investor", "优先已经有工厂付费的项目")
            await self.services["first"].tick()
            self.assertIn("1. 质检", (await messages("first", "investor"))[-1]["text"])
            await turn("founder", scope, "再说清楚")
            self.assertIn("投资经验", (await messages("founder", scope))[-1]["text"])
            new_service = discovery.Discovery(self.services["founder"].config)
            with discovery_store.database(new_service.data) as db:
                rules, _ = new_service._chat_context(db, scope)
                self.assertIn("只投种子轮", rules["required"])
                self.assertEqual(rules["priorities"], [PILOT, FUNDRAISE])
                self.assertFalse(db.execute("SELECT 1 FROM owner_chat_rules WHERE scope=?", (self.projects[1],)).fetchone())
            published = new_service._card(new_service._setting(scope), public=True)
            self.assertNotIn(text, str(published))
            self.assertNotIn("priorities", str(published))
            self.assertEqual((await self.clients["first"].post("/workspace/owner-chat",
                             json=dict(scope=scope, id=str(uuid4()), body=text))).status_code, 403)

    async def test_new_priority_wording_does_not_reopen_verified_requirements(self):
        def model(data, purpose, instructions, payload, **kwargs):
            if purpose == "私聊修改筛选条件":
                return {"action": "edit", "prefer": ["能引荐下一轮融资"]}
            if purpose == "discovery-priorities":
                self.assertEqual(payload["待核对偏好"], ["能引荐下一轮融资"])
                support = payload["对方公开字段"]["资源支持"]
                return {"priority_quotes": [FUNDRAISE if FUNDRAISE in support else ""]}
            self.assertEqual(purpose, "discovery-match")
            self.assertNotIn("融资阶段", payload["对方明确条件"])
            return {"status": "unknown", "reason": "投资阶段未确认。"}

        scope = self.projects[0]
        with patch("model_usage.ask", side_effect=model):
            await self.post("founder", "owner-chat", scope=scope, id=str(uuid4()), body="我最看重能引荐下一轮融资。")
            await self.services["founder"].tick()
        snapshot = (await self.clients["founder"].get("/workspace")).json()
        thread = next(room for room in snapshot["recommendations"] if room["scope"] == scope)
        reply = thread["messages"][-1]["text"]
        self.assertIn("1. second", reply)
        self.assertIn(FUNDRAISE, reply)
        self.assertIn("2. first", reply)
        self.assertNotIn("late。", reply)
        self.assertNotIn("unknown。", reply)

    @unittest.skipUnless(os.getenv("RUN_LIVE_DEEPSEEK") == "1", "真实模型验证需显式开启")
    async def test_live_private_chat_changes_first_choice(self):
        scope = self.projects[0]
        sentences = [
            ("只找投种子轮的投资人。我最看重能引荐下一轮融资。", "second", FUNDRAISE),
            ("种子轮的要求不变，现在我最看重有人引荐工厂试点客户。", "first", "引荐工厂试点客户"),
        ]
        for text, first, quote in sentences:
            await self.post("founder", "owner-chat", scope=scope, id=str(uuid4()), body=text)
            await self.services["founder"].tick()
            snapshot = (await self.clients["founder"].get("/workspace")).json()
            thread = next(r for r in snapshot["recommendations"] if r["scope"] == scope)
            reply = thread["messages"][-1]["text"]
            self.assertIn("1. " + first, reply)
            self.assertIn(quote, reply.splitlines()[0])
            self.assertNotIn("late。", reply)
            self.assertNotIn("unknown。", reply)

    async def test_existing_shortlist_moves_to_chat_with_evidence_and_withdrawal(self):
        import discovery_store as state

        investor = self.services["first"]
        with state.database(investor.data) as db:
            db.execute("INSERT INTO shortlists VALUES(?,?,?,?,1)",
                       ("investor", state.dump(["stages:种子轮"]), state.dump(["progress:" + PAID]), "[]"))
        await investor.tick()
        with state.database(investor.data) as db:
            rules, _ = investor._chat_context(db, "investor")
        self.assertIn("种子轮", rules["required"])
        self.assertEqual(rules["priorities"], [PAID])
        await self.post("first", "owner-chat", scope="investor", id=str(uuid4()), body="看看推荐")
        with patch("model_usage.ask", return_value={"status":"fit","reason":"种子轮。","priority_quotes":[""]}):
            await investor.tick()
            snap = (await self.clients["first"].get("/workspace")).json()
            reply = snap["recommendations"][0]["messages"][-1]["text"]
            self.assertIn("1. 质检", reply)
            self.assertIn("已有两家工厂付费", reply)
            await self.post("founder", "discovery-configure", scope=self.projects[0], published=False)
            await self.services["founder"].tick()
            await investor.tick()
            snap = (await self.clients["first"].get("/workspace")).json()
            self.assertNotIn("质检", snap["recommendations"][0]["messages"][-1]["text"])
        self.assertEqual((await self.clients["first"].post("/workspace/shortlist",json={})).status_code, 410)

    async def test_plain_priority_commands_reorder_known_public_cards_without_model(self):
        scope = self.projects[0]
        with patch("model_usage.ask", return_value={}) as model:
            for text, expected in [("优先帮我找下一轮融资", "second"), ("优先引荐工厂试点客户", "first")]:
                await self.post("founder", "owner-chat", scope=scope, id=str(uuid4()), body=text)
                await self.services["founder"].tick()
                snap = (await self.clients["founder"].get("/workspace")).json()
                reply = next(r for r in snap["recommendations"] if r["scope"] == scope)["messages"][-1]["text"]
                self.assertIn("1. " + expected, reply)
            self.assertFalse(any(c.args[1] == "私聊修改筛选条件" for c in model.call_args_list))
