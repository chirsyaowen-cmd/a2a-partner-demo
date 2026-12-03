from quality_fixtures import accepted
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx

import directory
import discovery
import knowledge
import model_usage


class DiscoveryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        app = directory.create_app(self.root / "directory", "local-token")
        client = httpx.AsyncClient
        boundary = patch.object(discovery.httpx, "AsyncClient", side_effect=lambda **kwargs: client(
            transport=httpx.ASGITransport(app=app), **kwargs
        ))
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
            self.configure(founder, later, "医疗诊断", fields={"stages": ["成长期"]})
            await founder.tick()
            await investor.tick()
            self.assertEqual({m["summary"]: m["status"] for m in investor.snapshot()["matches"]},
                             {"工厂质检": "fit", "医疗诊断": "mismatch"})
            founder.configure(first, dict(enabled=False, published=False))
            await founder.tick()
            await investor.tick()
            self.assertEqual([m["summary"] for m in investor.snapshot()["matches"]], ["医疗诊断"])
            model.assert_not_called()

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
