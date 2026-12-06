import asyncio
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx

import discovery_store
import project_research as research
from partner_web import Instance, workspace


def source(site, quote):
    return dict(title=site + "产品说明", url="https://" + site + ".example/product", site_name=site,
                snippet=quote, published_at=None)


class ResearchTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg = Instance("投资人", "", "https://investor.example", "", self.data,
                       investor_endpoints={"demo-lin-yue": "https://lin.example"})
        app = workspace(cfg, 8765)
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            base_url=cfg.public_url, transport=httpx.ASGITransport(app=app),
            headers={"X-Workspace-Action": "1"}))
        await self.post("role", participant_role="investor")
        self.project = source("Target", "这个项目提供纸箱拆垛识别功能。")
        self.rival = source("Rival", "机器人可以识别两种不同规格的纸箱。")
        self.enterContext(patch("public_search.verify_excerpt", return_value=True))

    async def post(self, op, **payload):
        response = await self.client.post("/workspace/" + op, json=payload)
        response.raise_for_status()
        return response.json()

    async def test_demo_bookmark_opens_private_chat_at_third_venue_table(self):
        response = await self.client.get("/workbench", params={"research": research.DEMO_CONTEXT})
        self.assertEqual(response.headers["location"], "/assets/venue/chat.html?desk=3&mode=research#private")
        self.assertEqual((await self.client.get(response.headers["location"])).status_code, 200)

    async def enter_third_desk(self, host=""):
        response = await self.client.get("/venue/desk-3")
        self.assertEqual(response.headers["cache-control"], "no-store")
        url = httpx.URL(response.headers["location"])
        self.assertEqual(url.host, host)
        self.assertEqual(url.path, "/assets/venue/chat.html")
        self.assertEqual(url.fragment, "table")
        self.assertEqual((url.params["desk"], url.params["mode"]), ("3", "research"))
        return f"{research.DEMO_CONTEXT}/{UUID(url.params['run'])}"

    async def test_third_desk_opens_in_investor_workspace(self):
        await self.enter_third_desk()
        await self.post("role", participant_role="founder")
        await self.enter_third_desk("lin.example")

    async def test_venue_reentry_starts_fresh_and_reload_keeps_this_run(self):
        first = await self.enter_third_desk()
        session = await self.post("research-open", context=first)
        with patch("public_search.search_public_web", return_value=[]):
            await self.post("research", project=session["project"], id=str(uuid4()), body="本场的问题")
        second = await self.enter_third_desk()
        self.assertNotEqual(first, second)
        self.assertEqual((await self.post("research-open", context=second))["messages"], [])
        self.assertEqual((await self.post("research-open", context=research.DEMO_CONTEXT))["messages"], [])
        history = await self.post("research-open", context=first)
        self.assertEqual([m["text"] for m in history["messages"]], ["本场的问题"])
        workbench = (await self.client.get("/workspace")).json()
        self.assertFalse({first, second} & {r["id"] for r in workbench["research_threads"]})

    async def test_chat_page_and_report_script_revalidate_cached_versions(self):
        for path in ("/assets/venue/chat.html", "/assets/venue/desk-research.js?v=group-search"):
            response = await self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "no-cache")
            cached = await self.client.get(path, headers={"If-None-Match": response.headers["etag"]})
            self.assertEqual(cached.status_code, 304)
            self.assertEqual(cached.headers["cache-control"], "no-cache")

    async def test_private_report_uses_current_card_and_returns_grounded_question_once(self):
        with discovery_store.database(self.data) as db:
            for key in ("p1", "p2"):
                db.execute("INSERT INTO discovery_directory VALUES(?,?)", (key, json.dumps(dict(
                    active=True, kind="project", owner_id="founder", name="演示创始人", project_info={"title":key},
                    fields={"sectors":["机器人"]}, summary="不应传给搜索的文字"))))
        first = await self.post("research-open", context="card/p1")
        await self.post("research-open", context="card/p2")
        self.assertEqual(first["name"], "p1")
        search = self.enterContext(patch("public_search.search_public_web", side_effect=[[self.project],[self.rival]]))
        question = "Rival 能处理两种纸箱，你们切换规格时需要停线吗？"
        model = self.enterContext(patch("clarifications.model_json", side_effect=[
            {"evidence":"E1","query":"混装拆垛"}, {"evidence":"E1","name":"Rival"},
            {"question":question, "competitor_fact":"Rival 可以识别两种规格的纸箱。"}]))
        request = dict(project=first["project"], id=str(uuid4()), body="帮我查")
        result = await self.post("research", **request)
        self.assertEqual(result["report"]["competitor"]["quote"], self.rival["snippet"])
        self.assertEqual(result["report"]["competitor"]["summary"], "Rival 可以识别两种规格的纸箱。")
        self.assertEqual(result["report"]["project"]["url"], self.project["url"])
        self.assertEqual(result["report"]["question"], question)
        self.assertEqual([c["kind"] for c in result["report"]["calls"]],
                         ["search","model","verify","search","model","verify","model"])
        self.assertEqual(result, await self.post("research", **request))
        reopened = await self.post("research-open", context="card/p1")
        self.assertEqual([(m["id"], m["report"]) for m in reopened["messages"]],
                         [(request["id"], result["report"])])
        self.assertEqual((await self.post("research-open", context="card/p2"))["messages"], [])
        self.assertEqual(search.call_count, 2)
        self.assertIn("p1", search.call_args_list[0].args[0])
        self.assertNotIn("不应传给搜索", str(search.call_args_list))
        self.assertIn(self.rival["snippet"], str(model.call_args.args[1]))
        snapshot = (await self.client.get("/workspace")).json()
        rooms = {r["id"]:r for r in snapshot["research_threads"]}
        self.assertEqual(len(rooms["card/p1"]["messages"]), 1)
        self.assertEqual(rooms["card/p2"]["messages"], [])
        self.assertNotIn(question, str((await self.client.get("/workspace/venue")).json()))
        await self.post("role", participant_role="founder")
        self.assertEqual((await self.client.get("/workspace")).json()["research_threads"], [])
        self.assertEqual((await self.client.post("/workspace/research", json=request)).status_code, 403)
        self.assertEqual((await self.client.post("/workspace/research-open", json=dict(context="demo/mech-mind"))).status_code, 403)

    async def test_unidentified_project_requires_public_name_and_unknown_card_is_rejected(self):
        with discovery_store.database(self.data) as db:
            db.execute("INSERT INTO discovery_directory VALUES('p',?)", (json.dumps(dict(
                active=True, kind="project", owner_id="other", name="投资对象的联系人")),))
        self.assertEqual(await self.post("research-open", context="card/p"), {"needs_name":True})
        result = await self.post("research-open", context="card/p", public_name="真实品牌")
        self.assertEqual(result, await self.post("research-open", context="card/p"))
        self.assertEqual(result["name"], "真实品牌")
        forged = await self.client.post("/workspace/research-open", json={"context":"card/missing","public_name":"伪造"})
        self.assertEqual(forged.status_code, 400)

    async def test_failed_model_step_retries_without_repeating_the_search(self):
        room = await self.post("research-open", context=research.DEMO_CONTEXT)
        payload = dict(project=room["project"], id=str(uuid4()), body="帮我查")
        error = research.qa.ModelReplyError("api_error", "连接中断", retryable=True)
        with patch("public_search.search_public_web", return_value=[self.project]) as search, patch(
                "clarifications.model_json", side_effect=[error, error]) as model:
            failed = await self.client.post("/workspace/research", json=payload)
            self.assertEqual(failed.status_code, 400)
            self.assertEqual(search.call_count, 1)
            self.assertEqual(model.call_count, 2)
            calls = failed.json()["calls"]
            self.assertEqual([c["kind"] for c in calls], ["search", "model", "model"])
            self.assertEqual(calls[-1]["detail"], "自动重试")
            self.assertIn("连接中断", calls[-1]["error"])
        with patch("public_search.search_public_web", return_value=[]):
            result = await self.post("research", **payload)
            self.assertEqual(await self.post("research", **payload), result)
        self.assertEqual(len((await self.post("research-open", context=room["project"]))["messages"]), 1)

    async def test_no_evidence_or_invented_citation_never_yields_a_question(self):
        with patch("public_search.search_public_web", return_value=[]):
            partial = research.make_report("项目", "", [])
            self.assertFalse(partial["question"])
            self.assertIsNone(partial["project"])
        with patch("public_search.search_public_web", side_effect=[[self.project], [self.rival]]), patch(
                "clarifications.model_json", side_effect=[{"evidence":"E1","query":"拆垛"}, {"evidence":"E99","name":"Rival"}]):
            partial = research.make_report("项目", "", [])
            self.assertIsNone(partial["competitor"])
            self.assertEqual(partial["question"], "")

    async def test_invitation_uses_its_assigned_project_and_never_uses_invitation_text(self):
        task = str(uuid4())
        with sqlite3.connect(self.data / "inbox.sqlite") as db:
            db.execute("INSERT INTO tasks(id,context_id,kind,status) VALUES(?,?,'task','{}')", (task,task))
        without_identity = await self.post("research-open", context="inbox/" + task)
        self.assertTrue(without_identity["needs_name"])
        await self.post("assign-project", id=task, name="公开项目名称")
        joined = await self.post("research-open", context="inbox/" + task)
        self.assertTrue(joined["project"].startswith("local/"))
        self.assertEqual(joined["name"], "公开项目名称")

    async def test_unverified_competitor_stays_a_lead(self):
        model = self.enterContext(patch("clarifications.model_json", side_effect=[
            {"evidence":"E1","query":"拆垛"},{"evidence":"E1","name":"Rival"}]))
        with patch("public_search.search_public_web", side_effect=[[self.project], [self.rival]]), patch(
                "public_search.verify_excerpt", side_effect=[True, False]):
            report = research.make_report("项目", "", [])
        self.assertFalse(report["competitor"]["verified"])
        self.assertFalse(report["question"])
        self.assertEqual(model.call_count, 2)

    async def test_live_research_steps_belong_to_the_request_and_investor(self):
        started, release = threading.Event(), threading.Event()
        def search(*args, **kwargs):
            started.set()
            if not release.wait(5):
                raise TimeoutError("测试未放行搜索")
            return []
        self.enterContext(patch("public_search.search_public_web", side_effect=search))
        project = (await self.post("research-open", context=research.DEMO_CONTEXT))["project"]
        query = {"project":project, "id":str(uuid4())}
        task = asyncio.create_task(self.post("research", **query, body="帮我查"))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 3))
            status = await self.client.get("/workspace/research-progress", params=query)
            self.assertEqual([step["kind"] for step in status.json()["calls"]], ["search"])
            other = await self.client.get("/workspace/research-progress", params={**query, "id":str(uuid4())})
            self.assertEqual(other.json()["calls"], [])
        finally:
            release.set()
            result = await task
        self.assertEqual([c["kind"] for c in result["report"]["calls"]], ["search"])
        self.assertEqual((await self.client.get("/workspace/research-progress", params=query)).json()["calls"], [])
        await self.post("role", participant_role="founder")
        self.assertEqual((await self.client.get("/workspace/research-progress", params=query)).status_code, 403)
