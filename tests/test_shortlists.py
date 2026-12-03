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

        def directory_client(**kwargs):
            return real_client(transport=httpx.ASGITransport(app=self.directory), **kwargs)

        patcher = patch.object(discovery.httpx, "AsyncClient", side_effect=directory_client)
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

    async def get(self, name, scope):
        res = await self.clients[name].get("/workspace/shortlist", params={"scope":scope})
        self.assertEqual(res.status_code, 200)
        return res.json()

    async def test_two_sided_lists_priority_reversal_and_manual_order(self):
        scope = self.projects[0]
        must = ["stages:种子轮", "sectors:工业 AI"]
        wants = ["support:"+PILOT, "support:"+FUNDRAISE]
        result = await self.post("founder", "shortlist", scope=scope, required=must, priorities=wants, revision=0)
        self.assertEqual([r["name"] for r in result["eligible"]], ["first","second"])
        self.assertIn("能帮你找工厂试用", result["eligible"][0]["reason"])
        self.assertIn("引荐工厂试点客户", result["eligible"][0]["reason"])
        self.assertEqual([r["name"] for r in result["pending"]], ["unknown"])
        self.assertEqual([r["name"] for r in result["outside"]], ["late"])
        self.assertEqual((await self.get("founder", self.projects[1]))["revision"], 0)

        inv = await self.post("first", "shortlist", scope="investor", required=must, priorities=["progress:"+PAID,"progress:"+TRIAL], revision=0)
        self.assertEqual([r["name"] for r in inv["eligible"]], ["质检","排产"])
        self.assertIn("已有两家工厂付费", inv["eligible"][0]["reason"])
        self.assertNotIn(PAID, inv["eligible"][1]["reason"])
        for name, listing in [("founder",result), ("first",inv)]:
            ids = [r["id"] for r in listing["eligible"]]
            moved = await self.post(name,"shortlist",scope=listing["scope"],manual=ids[::-1],previous=ids,revision=1)
            self.assertEqual(moved["eligible"][0]["id"], ids[1])
            self.assertTrue(moved["eligible"][0]["manual"])
            reopened = discovery.Discovery(self.services[name].config).shortlist(listing["scope"])
            self.assertEqual(reopened["eligible"][0], moved["eligible"][0])
            original = await self.post(name,"shortlist",scope=listing["scope"],manual=[],revision=2)
            self.assertEqual(original["eligible"][0]["id"], ids[0])
            updated = await self.post(name,"shortlist",scope=listing["scope"],required=must,
                                      priorities=listing["priorities"][::-1],revision=3)
            self.assertEqual(updated["eligible"][0]["id"], ids[1])
            self.assertIn("第 1 优先", updated["eligible"][0]["reason"])
            self.assertFalse(updated["eligible"][0]["manual"])
        self.assertEqual((await self.clients["first"].get("/workspace/shortlist",params={"scope":scope})).status_code,403)

    async def test_revocation_and_private_rules(self):
        scope = self.projects[0]
        await self.post("founder","shortlist",scope=scope,required=[],priorities=["support:"+PILOT],revision=0)
        self.assertFalse(any(k in self.services["founder"]._card(
            self.services["founder"]._live_settings()[0],public=True) for k in ("priorities","required","manual")))
        l = await self.post("first","shortlist",scope="investor",required=["progress:"+PAID],priorities=[],revision=0)
        self.assertEqual([r["name"] for r in l["eligible"]], ["质检"])
        await self.post("founder","discovery-configure",scope=scope,published=False)
        await self.services["founder"].tick()
        await self.services["first"].tick()
        after = await self.get("first","investor")
        self.assertFalse(after["eligible"])
        self.assertEqual(len(after["pending"]),1)
        response = await self.clients["first"].post("/workspace/shortlist",json={
            "scope":"investor","revision":0,"required":[],"priorities":[]})
        self.assertEqual(response.status_code,400)
        self.assertEqual((await self.get("first","investor"))["required"], ["progress:"+PAID])
