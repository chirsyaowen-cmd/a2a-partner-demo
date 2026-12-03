from quality_fixtures import accepted
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx

import disclosures
import directory
import discovery
import discovery_store
import knowledge
import model_usage


class DiscoveryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        app = directory.create_app(self.root / "directory", "local-token")
        class DirectoryClient(httpx.AsyncClient):
            def __init__(self, **kwargs):
                super().__init__(transport=httpx.ASGITransport(app=app), **kwargs)

        boundary = patch.object(discovery.httpx, "AsyncClient", DirectoryClient)
        boundary.start()
        self.addCleanup(boundary.stop)

    def service(self, name, role):
        config = SimpleNamespace(data=self.root / name, name=name, public_url=f"http://{name}.test",
                                 token="local-token", directory_url="http://directory.test", discovery_interval=1,
                                 daily_token_budget=18000)
        service = discovery.Discovery(config)
        with closing(sqlite3.connect(config.data / "profile.sqlite")) as db, db:
            db.execute("INSERT INTO profile VALUES(1,?)", (role,))
        return service

    def project(self, service, summary):
        project = str(uuid4())
        with closing(sqlite3.connect(service.data / "profile.sqlite")) as db, db:
            db.execute("""
                INSERT INTO projects(project_id,version,filename,pages,passages,active,introduction,status)
                VALUES(?,?,'BP.pdf',1,'[]',0,?,'confirmed')
            """, (project, str(uuid4()), summary))
        return "project:" + project

    @staticmethod
    def configure(service, scope, summary, criteria="", fields=None):
        service.configure(scope, dict(enabled=True, published=True, summary=summary, criteria=criteria,
                                      fields=fields or {}))

    async def test_owner_gets_one_private_comparison_per_change(self):
        founder = self.service("founder", "founder")
        scope = self.project(founder, "种子轮团队")
        factory = self.service("factory", "investor")
        clinic = self.service("clinic", "investor")
        for service, summary in ((factory, "可以引荐工厂。"), (clinic, "可以引荐医院。")):
            service.configure("investor", dict(enabled=False, published=True, summary=summary,
                                                fields={"stages": ["种子轮"]}))
            await service.tick()

        def assess(data, purpose, instructions, payload, **kwargs):
            priority = payload["我的委托"]
            summary = payload["项目或投资人公开摘要"]
            quote = summary if priority[-2:] in summary else ""
            return dict(status="fit", reason="对方投资你需要的种子轮。", priority=priority, priority_quote=quote)

        def messages(role="founder"):
            with discovery_store.database(founder.data) as db:
                rooms = discovery_store.owner_threads(db, role)
                return [m["text"] for room in rooms for m in room["messages"]]

        with patch.object(model_usage, "ask", side_effect=assess):
            for priority, first, other in (("优先工厂", "factory", "clinic"), ("优先医院", "clinic", "factory")):
                self.configure(founder, scope, "种子轮团队", priority, {"stages": ["种子轮"]})
                await founder.tick()
                self.assertEqual(founder.snapshot()["matches"][0]["peer_name"], first)
                text = messages()[-1]
                self.assertIn("建议先聊" + first, text)
                self.assertIn(priority, text)
                self.assertIn("可以引荐" + priority[-2:], text)
                self.assertIn(other + "也符合基本条件", text)
            self.assertEqual(len(messages()), 2)
            self.assertEqual(messages("investor"), [])

            # The other candidate has now provided the same capability. Both should be recommended.
            factory.configure("investor", dict(summary="可以引荐医院。"))
            await factory.tick()
            await founder.tick()
            self.assertIn("推荐factory", messages()[-1])
            self.assertIn("推荐clinic", messages()[-1])
            self.assertNotIn("先聊", messages()[-1])
            restarted = discovery.Discovery(founder.config)
            await restarted.tick()
            self.assertEqual(len(messages()), 3)
            with discovery_store.database(clinic.data) as db:
                self.assertEqual(discovery_store.owner_threads(db, "investor"), [])

    def test_priority_quote_must_preserve_limits_and_come_from_the_peer(self):
        wishes = ["优先引荐医院"]
        peer = {"summary": "暂时无法引荐医院。", "fields": {}}
        for priority, quote in ((wishes[0], "引荐医院"), (wishes[0], "可以引荐医院"),
                                ("优先出资", peer["summary"])):
            result = {"priority": priority, "priority_quote": quote}
            self.assertNotIn("quote", discovery._priority_basis(result, wishes, peer, []))

    async def test_directory_finds_new_projects_without_model_and_hides_withdrawn_cards(self):
        founder = self.service("founder", "founder")
        investor = self.service("investor", "investor")
        first = self.project(founder, "工厂质检")
        self.configure(founder, first, "工厂质检", fields={"stages": ["种子轮"]})
        self.configure(investor, "investor", "产业投资", fields={"stages": ["种子轮"]})
        with patch.object(model_usage, "ask") as model:
            await founder.tick()
            await investor.tick()
            await founder.tick()
            self.assertEqual(founder.snapshot()["matches"][0]["status"], "fit")
            self.assertEqual(investor.snapshot()["matches"][0]["status"], "fit")
            later = self.project(founder, "医疗诊断")
            self.configure(founder, later, "医疗诊断", fields={"stages": ["种子轮"]})
            await founder.tick()
            await investor.tick()
            self.assertEqual({m["summary"]: m["status"] for m in investor.snapshot()["matches"]},
                             {"工厂质检": "fit", "医疗诊断": "fit"})
            founder.configure(first, dict(enabled=False, published=False))
            await founder.tick()
            await investor.tick()
            self.assertEqual([m["summary"] for m in investor.snapshot()["matches"]], ["医疗诊断"])
            model.assert_not_called()

    async def test_discovery_customer_names_require_a_new_owner_decision(self):
        founder = self.service("founder","founder")
        investor = self.service("investor","investor")
        scope = self.project(founder,"有制造业试点。")
        self.configure(founder,scope,"有制造业试点。")
        self.configure(investor,"investor","关注制造业")
        await founder.tick()
        await investor.tick()
        project_id = scope.removeprefix("project:")
        with discovery_store.database(founder.data) as db:
            disclosures.save_settings(db,project_id,dict(version="",pilot_count=3,industry="制造业",customer_names="甲公司"))
        self.configure(founder,scope,"制造业项目。甲公司正在参与试点。")
        public_card = founder._card(founder._setting(scope),public=True)
        self.assertEqual(public_card["summary"],"制造业项目。")
        payload = dict(kind="question", request_id=str(uuid4()), target_card_id=founder.identity["id"]+":"+project_id,
                       question="有几家试点？",receipt="b"*64,sender_card=dict(investor._card(investor._setting("investor"),public=True),revision=1))
        self.assertIn("3 家",(await founder.receive(payload))["answer"])
        question = dict(payload,request_id=str(uuid4()),question="能透露客户名字吗？")
        self.assertEqual((await founder.receive(question))["status"],"waiting_owner")
        self.assertNotIn("answer",await founder.receive(question))
        with self.assertRaises(ValueError):
            founder.answer(question["request_id"],"甲公司")
        with discovery_store.database(founder.data) as db:
            card, = disclosures.owner_cards(db,[])
            disclosures.decide(db,card["id"],dict(project_id=project_id,decision="approve",text=card["preview"]))
        with self.assertRaises(ValueError):
            await founder.receive(dict(question,kind="answer-status",receipt="a"*64))
        self.assertEqual((await founder.receive(question))["answer"],"甲公司正在参与试点（创始人自述）。")
        self.assertEqual((await founder.receive(dict(question,request_id=str(uuid4()))))["status"],"waiting_owner")
        self.assertFalse(knowledge.facts(founder.data,scope,shared_only=True))

        progress = dict(payload, request_id=str(uuid4()), question="最近进展怎么样？")
        quote = "甲公司正在参与试点。"
        with patch.object(founder, "_model", return_value={"id":"summary:1"}), \
             patch("response_quality.inspect", return_value=accepted(progress["question"], quote)):
            self.assertEqual((await founder.receive(progress))["status"], "waiting_owner")
            self.assertNotIn("answer", await founder.receive(progress))
        with discovery_store.database(founder.data) as db:
            card, = [c for c in disclosures.owner_cards(db,[]) if c["question"] == progress["question"]]
            self.assertEqual(card["proposed_reply"], quote)
            disclosures.decide(db,card["id"],dict(project_id=project_id,decision="approve",text=quote))
        self.assertEqual((await founder.receive(dict(progress,kind="answer-status")))["answer"], quote)

    async def test_reply_replay_memory_scope_and_retraction(self):
        founder = self.service("founder", "founder")
        investor = self.service("investor", "investor")
        alpha = self.project(founder, "工厂质检")
        beta = self.project(founder, "医疗诊断")
        self.configure(founder, alpha, "工厂质检")
        self.configure(founder, beta, "医疗诊断")
        self.configure(investor, "investor", "产业投资")
        await founder.tick()
        await investor.tick()

        target = investor.identity["id"] + ":investor"
        first = str(uuid4())
        payload = dict(kind="question", request_id=first, target_card_id=target,
                       question="能安排客户试点吗？", topic="客户试点",
                       sender_card=dict(founder._card(founder._setting(alpha), public=True), revision=1))
        with patch.object(model_usage, "ask", side_effect=lambda data,purpose,instructions,payload,**kw:
            accepted(payload["问题"],payload["本人原话"]) if purpose=="response-quality" else ({"assessment_valid":True} if purpose=="response-evidence-check" else {"id":None})) as model:
            self.assertEqual((await investor.receive(payload))["status"], "waiting_owner")
            self.assertEqual((await investor.receive(payload))["status"], "waiting_owner")
            self.assertEqual(model.call_count, 1)
            self.assertEqual(len(investor.snapshot()["questions"]), 1)
            fact = investor.answer(first, "只可以介绍一家工厂。")
            self.assertTrue(fact["shared"])
            self.assertIn("记住", fact["notice"])
            self.assertEqual(investor.answer(first, "只可以介绍一家工厂。")["id"], fact["id"])
            with self.assertRaises(ValueError):
                investor.answer(first, "更换同一个问题的答复。")
            self.assertEqual((await investor.receive(payload))["answer"], "只可以介绍一家工厂。")
            beta_payload = dict(payload, request_id=str(uuid4()),
                                sender_card=dict(founder._card(founder._setting(beta), public=True), revision=1))
            self.assertEqual((await investor.receive(beta_payload))["status"], "waiting_owner")
            self.assertEqual(investor.snapshot()["memories"][0]["source_scope"], fact["scope"])
            knowledge.revise(investor.data, fact["id"], fact["revision"], retract=True)
            withdrawn = await investor.receive(dict(payload, kind="answer-status"))
            self.assertEqual(withdrawn["status"], "unavailable")
            self.assertNotIn("answer", withdrawn)
            self.assertNotIn(fact["id"], [item["id"] for item in investor.snapshot()["memories"]])

    async def test_free_text_differences_reach_semantic_assessment_and_cache(self):
        cases = [
            ("sectors", "工业 AI", "智能制造", "用 AI 做工厂视觉质检。", "fit"),
            ("stages", "种子轮", "Seed", "正在进行 Seed 轮融资。", "fit"),
            ("support", "引荐工厂试点客户", "制造业客户对接", "可介绍工厂试点客户。", "fit"),
            ("support", "引荐工厂试点客户", "制造业研究", "仅研究制造业，无法介绍工厂客户。", "mismatch"),
        ]
        for index, (field, wanted, offered, summary, expected) in enumerate(cases):
            with self.subTest(field=field, offered=offered):
                founder = self.service(f"founder{index}", "founder")
                investor = self.service(f"investor{index}", "investor")
                project = self.project(founder, summary)
                founder.configure(project, dict(enabled=False, published=True, summary=summary,
                                                criteria="", fields={field: [offered]}))
                self.configure(investor, "investor", "投资人", fields={field: [wanted]})
                await founder.tick()
                with patch.object(model_usage, "ask", return_value={"status": expected, "reason": "按原文判断"}) as model:
                    await investor.tick()
                    match = next(m for m in investor.snapshot()["matches"] if m["peer_name"] == f"founder{index}")
                    self.assertEqual(match["status"], expected)
                    payloads = [call.args[3] for call in model.call_args_list]
                    self.assertTrue(any(payload.get("对方明确条件", {}).get(discovery.FIELDS[field]) == [offered]
                                        for payload in payloads))
                    calls = model.call_count
                    await investor.tick()
                    await investor.tick()
                    self.assertEqual(model.call_count, calls)

    async def test_wording_difference_with_unavailable_model_is_not_rejected(self):
        founder = self.service("founder", "founder")
        investor = self.service("investor", "investor")
        project = self.project(founder, "工厂视觉质检")
        self.configure(founder, project, "工厂视觉质检", fields={"sectors": ["智能制造"]})
        self.configure(investor, "investor", "产业投资", fields={"sectors": ["工业 AI"]})
        await founder.tick()
        with patch.object(model_usage, "ask", return_value={}):
            await investor.tick()
        self.assertEqual(investor.snapshot()["matches"][0]["status"], "unavailable")

    async def test_previous_policy_result_is_rechecked_once(self):
        founder = self.service("founder", "founder")
        investor = self.service("investor", "investor")
        project = self.project(founder, "工厂视觉质检")
        self.configure(founder, project, "工厂视觉质检", fields={"sectors": ["智能制造"]})
        self.configure(investor, "investor", "产业投资", fields={"sectors": ["工业 AI"]})
        await founder.tick()
        with patch.object(discovery, "POLICY_VERSION", 2), patch.object(
            model_usage, "ask", return_value={"status": "mismatch", "reason": "旧判断"}
        ):
            await investor.tick()
        self.assertEqual(investor.snapshot()["matches"][0]["status"], "mismatch")
        with patch.object(model_usage, "ask", return_value={"status": "fit", "reason": "按完整资料重新判断"}) as model:
            await investor.tick()
            await investor.tick()
            self.assertEqual(investor.snapshot()["matches"][0]["status"], "fit")
            self.assertEqual(model.call_count, 1)

    @unittest.skipUnless(os.getenv("RUN_LIVE_DEEPSEEK") == "1", "真实模型验证需显式开启")
    async def test_live_semantic_wording_capability_and_negation(self):
        cases = [
            ("sectors", "工业 AI", "智能制造", "种子轮团队，用人工智能进行工厂视觉质检。", "", "fit"),
            ("stages", "种子轮", "Seed", "我们目前正在进行 Seed 轮融资。", "", "fit"),
            ("sectors", "工业 AI", "智能制造", "只销售传统机械设备，明确没有 AI 产品或 AI 技术。", "需要人工智能产品", "mismatch"),
            ("support", "引荐工厂试点客户", "制造业研究", "仅提供制造业研究报告，明确无法引荐工厂试点客户。", "必须能引荐工厂试点客户", "mismatch"),
            ("sectors", "工业 AI", "制造业人工智能", "我们用AI做工厂质检，已有一家付费试点，款项已到账。", "至少一家付费试点", "fit"),
            ("sectors", "工业 AI", "制造业人工智能", "我们用AI做工厂质检，但尚无付费试点，所有试点免费。", "至少一家付费试点", "mismatch"),
        ]
        for index, (field, wanted, offered, summary, criteria, expected) in enumerate(cases):
            with self.subTest(offered=offered, expected=expected):
                founder = self.service(f"livefounder{index}", "founder")
                investor = self.service(f"liveinvestor{index}", "investor")
                project = self.project(founder, summary)
                founder.configure(project, dict(enabled=False, published=True, summary=summary,
                                                criteria="", fields={field: [offered]}))
                self.configure(investor, "investor", "虚构演示投资人", criteria=criteria, fields={field: [wanted]})
                await founder.tick()
                await investor.tick()
                match = next(m for m in investor.snapshot()["matches"] if m["peer_name"] == f"livefounder{index}")
                print(f"\n{wanted} / {offered} -> {match['status']}: {match['reason']}")
                before = model_usage.snapshot(investor.data)["calls"]
                await investor.tick()
                after = model_usage.snapshot(investor.data)["calls"]
                founder.configure(project, dict(enabled=False, published=False))
                investor.configure("investor", dict(enabled=False, published=False))
                await founder.tick()
                await investor.tick()
                self.assertEqual(match["status"], expected)
                self.assertEqual(after, before)

    async def test_budget_defer_does_not_repeat_model_on_unchanged_ticks(self):
        founder = self.service("founder", "founder")
        investor = self.service("investor", "investor")
        project = self.project(founder, "工厂质检")
        self.configure(founder, project, "工厂质检")
        self.configure(investor, "investor", "产业投资", criteria="只看有付费试点的工业企业")
        await founder.tick()
        with patch.object(model_usage, "ask", side_effect=model_usage.BudgetExceeded) as model:
            for _ in range(3):
                await investor.tick()
            self.assertEqual(model.call_count, 1)
        self.assertEqual(investor.snapshot()["matches"][0]["status"], "budget")
        self.assertEqual(investor.snapshot()["usage"]["budget"], 18000)
