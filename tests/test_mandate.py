import os
import tempfile
import unittest
from contextlib import AsyncExitStack
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

import directory
import discovery
import discovery_store as store
import mandate
from partner_web import Instance, workspace


def amount(low, high=None, currency="CNY", strict=False):
    return dict(min=low * 10000, max=(high or low) * 10000, currency=currency, strict=strict)


class MandateTests(unittest.TestCase):
    def test_natural_answers_and_unconfirmed_total(self):
        with patch("model_usage.ask", return_value={}) as model:
            for text, expected in [
                ("我们通常单笔投人民币100–300万", amount(100, 300)),
                ("这个项目希望一位投资人出200万元人民币", amount(200)),
                ("把单人目标改成USD 1.5万", amount(1.5, currency="USD")),
                ("还没想好", None), ("暂不披露", None),
            ]:
                self.assertEqual(mandate.interpret(None, "investor", "amount", text), expected)
            self.assertEqual(mandate.interpret(None, "investor", "cases", "暂无案例"), [])
            model.assert_not_called()
        quote = "本轮融资人民币1000万元"
        with patch("model_usage.ask", return_value={"suggestions":{"amount":{"value":amount(1000), "quote":quote}}}):
            self.assertEqual(mandate.suggestions(None, "project:demo", ["amount"], quote), {})
            with self.assertRaises(ValueError):
                mandate.interpret(None, "project:demo", "amount", quote)
        with self.assertRaises(ValueError), patch("model_usage.ask", return_value={}):
            mandate.interpret(None, "investor", "amount", "200万")

    @unittest.skipUnless(os.getenv("RUN_LIVE_DEEPSEEK") == "1", "真实模型验证需显式开启")
    def test_live_agent_reads_single_investment_and_anonymous_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            source = "这轮计划融人民币1000万，希望一位投资人出人民币200万。优先找投过农业科技的投资人。"
            found = mandate.suggestions(data, "project:demo", ["amount", "targets"], source)
            self.assertEqual(found["amount"]["value"], amount(200))
            self.assertIn("农业科技", found["targets"]["value"])
            cases = mandate.interpret(data, "investor", "cases", "我去年投过一家做果园传感器的公司，属于农业科技。")
            self.assertTrue(any("果园传感器" in c["name"] and c["sector"] == "农业科技" for c in cases))

    def test_boundary_currency_and_hard_range(self):
        for value, expected in [(amount(200, 300), (0, False)), (None, (1, False)),
                                (amount(100, 200, "USD"), (1, False)), (amount(201), (2, False)),
                                (amount(201, strict=True), (2, True))]:
            order, conflict, reason = mandate.compare({"amount":amount(100, 200)}, {"amount":value})
            self.assertEqual((order[0], conflict), expected)
            self.assertIn(("吻合", "待确认", "范围" if conflict else "差距")[order[0]], reason)


class MandateWorkspaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_intake_publication_restart_and_ranking(self):
        with tempfile.TemporaryDirectory() as tmp, patch("model_usage.ask", return_value={}):
            root = Path(tmp)
            apps, clients = {}, {}
            real_client = httpx.AsyncClient
            async def dispatch(request):
                app = apps[str(request.url.copy_with(path="/", query=None)).rstrip("/")]
                return await httpx.ASGITransport(app=app).handle_async_request(request)
            transport = httpx.MockTransport(dispatch)
            async with AsyncExitStack() as stack:
                stack.enter_context(patch.object(httpx, "AsyncClient", side_effect=lambda **kw: real_client(transport=transport, **kw)))
                apps["http://directory.test"] = directory.create_app(root/"directory")
                for index, name in enumerate(["founder", "fit", "pending", "outside"]):
                    origin = f"http://{name}.test"
                    config = Instance(name, "", origin, "", root/name, directory_url="http://directory.test")
                    apps[origin] = workspace(config, 8800+index)
                    clients[name] = await stack.enter_async_context(real_client(base_url=origin, transport=transport,
                                                                    headers={"X-Workspace-Action":"1"}))

                async def post(name, op, **payload):
                    response = await clients[name].post("/workspace/"+op, json=payload)
                    self.assertEqual(response.status_code, 200, response.text)
                    return response.json()

                def service(name):
                    return apps[f"http://{name}.test"].state.discovery

                async def matches(name):
                    return (await clients[name].get("/workspace/discovery")).json()["matches"]

                async def remember(name, scope, **changes):
                    draft = await post(name, "intake-start", scope=scope)
                    answers = {k:None for k in draft["topics"]} | draft["answers"] | changes
                    shared = [k for k in ("amount", "cases") if answers.get(k)]
                    await post(name, "intake-confirm", scope=scope, answers=answers,
                               revision=draft["revision"], shared=shared)
                    return answers

                scope = "project:"+str(uuid4())
                other = "project:"+str(uuid4())
                for name in clients:
                    await post(name, "role", participant_role="founder" if name == "founder" else "investor")
                with store.database(root/"founder") as db:
                    for item in (scope, other):
                        db.execute("""INSERT INTO projects(project_id,version,filename,pages,passages,active,introduction,status)
                                      VALUES(?,?,'a.pdf',1,'[]',0,'本轮融资人民币1000万','confirmed')""",
                                   (item[8:], str(uuid4())))
                for name, value in [("fit", amount(100,300)), ("pending", None), ("outside", amount(20,50))]:
                    await remember(name, "investor", amount=value, stages=["种子轮"])
                    await post(name, "discovery-configure", scope="investor", enabled=True, published=True)
                    await service(name).tick()
                # No field is persisted from draft generation or interpretation alone.
                initial = await post("founder", "intake-start", scope=scope)
                await post("founder", "intake-interpret", scope=scope, topic="amount", answer="还没定")
                self.assertEqual((await post("founder", "intake-start", scope=scope))["answers"], initial["answers"])
                await remember("founder", scope, targets=["工业 AI"], stages=["种子轮"])
                await post("founder", "discovery-configure", scope=scope, enabled=True, published=True)
                await service("founder").tick()
                self.assertTrue(all("金额待确认" in m["funding_reason"] and m["status"] != "mismatch"
                                    for m in await matches("founder")))
                reopened = discovery.Discovery(service("founder").config)
                saved = reopened.intake(scope, "start", {})
                self.assertIn("amount", saved["answers"])
                self.assertIsNone(saved["answers"]["amount"])
                self.assertEqual(saved["suggestions"], {})
                self.assertNotIn("amount", (await post("founder", "intake-start", scope=other))["answers"])

                await remember("founder", scope, amount=amount(200))
                await service("founder").tick()
                ranked = await matches("founder")
                self.assertEqual([m["peer_name"] for m in ranked], ["fit", "pending", "outside"])
                self.assertEqual([m["status"] for m in ranked], ["fit"] * 3)
                await service("fit").tick()
                self.assertIn("金额吻合", (await matches("fit"))[0]["funding_reason"])

                case = dict(name="匿名质检项目", sector="工业AI")
                await remember("pending", "investor", amount=amount(150,250), cases=[case])
                await service("pending").tick()
                await service("founder").tick()
                first = (await matches("founder"))[0]
                self.assertEqual(first["peer_name"], "pending")
                self.assertIn(case["name"], first["funding_reason"])
                await remember("outside", "investor", amount=amount(20,50,strict=True))
                await service("outside").tick()
                await service("founder").tick()
                self.assertEqual((await matches("founder"))[-1]["status"], "mismatch")
                rooms = (await clients["founder"].get("/workspace")).json()["recommendations"]
                latest = next(room for room in rooms if room["scope"] == scope)["messages"][-1]["text"]
                self.assertIn("pending", latest)
                self.assertNotIn("outside", latest)

                # Withdrawing either item removes it from both the directory and outgoing question cards.
                draft = await post("pending", "intake-start", scope="investor")
                await post("pending", "intake-confirm", scope="investor", revision=draft["revision"],
                           answers=draft["answers"], shared=[])
                stale = await clients["pending"].post("/workspace/intake-confirm", json=dict(scope="investor",
                    revision=draft["revision"], answers=draft["answers"], shared=["cases"]))
                self.assertEqual(stale.status_code, 400)
                await service("pending").tick()
                await service("founder").tick()
                row = next(r for r in await matches("founder") if r["peer_name"] == "pending")
                self.assertIn("金额待确认", row["funding_reason"])
                self.assertNotIn(case["name"], row["funding_reason"])
                self.assertNotIn("funding", service("pending")._card(service("pending")._setting("investor"), public=False))
                self.assertTrue((await clients["pending"].get("/workspace/memories")).json()["mandates"])
                self.assertEqual((await clients["founder"].post("/workspace/intake-start", json={"scope":"investor"})).status_code, 403)
