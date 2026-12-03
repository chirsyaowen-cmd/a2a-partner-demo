import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from partner_web import Instance, workspace


class InvestorSearchTest(unittest.IsolatedAsyncioTestCase):
    async def test_confirmed_brief_matching_and_retry_recipient(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            endpoints = {"demo-lin-yue": "https://lin.example", "demo-zhou-heng": "https://zhou.example"}
            app = workspace(Instance("创业者", "", "https://founder.example", "", root,
                                     investor_endpoints=endpoints), 8770)
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://founder.example",
                headers={"X-Workspace-Action": "1"}
            ) as client:
                search = "/workspace/find-investors"
                criteria = {"stages": "种子轮", "sectors": "工业 AI", "support": "引荐工厂试点客户"}
                self.assertEqual((await client.post(search, json={"criteria": criteria})).status_code, 403)
                await client.post("/workspace/role", json={"participant_role": "founder"})
                project = str(uuid4())
                with closing(sqlite3.connect(root / "profile.sqlite")) as db, db:
                    db.execute("""INSERT INTO projects(project_id,version,filename,pages,passages,active,
                        introduction,preference,status) VALUES(?, 'v1','BP.pdf',1,'[]',1,?,?, 'confirmed')""",
                        (project, "我们在做种子轮工业 AI", "希望引荐工厂"))
                with patch("investor_search.model_json", return_value=criteria) as model:
                    result = await client.post("/workspace/investor-criteria", json={"project_id": project, "revision": 1})
                    self.assertEqual(result.json(), criteria)
                    self.assertEqual(model.call_args.args[1]["偏好"], "希望引荐工厂")
                async def matches(criteria):
                    response = await client.post(search, json={"criteria": criteria})
                    self.assertEqual(response.status_code, 200)
                    return response.json()["matches"]

                lin, = await matches(criteria)
                self.assertEqual((lin["name"], len(lin["reasons"])), ("林玥", 3))
                zhou, = await matches(dict(criteria, stages="成长期", support="拓展制造业大客户"))
                self.assertEqual(zhou["name"], "周衡")
                shen, = await matches({"sectors": "企业软件"})
                self.assertFalse(shen["reachable"])
                self.assertEqual(await matches(dict(criteria, sectors="医疗器械")), [])
                self.assertEqual((await client.post(search, json={"criteria": {}})).status_code, 400)

                invite = {"id": str(uuid4()), "body": "请了解我们的项目。"}
                self.assertEqual((await client.post("/workspace/send", json=dict(invite, investor_id=shen["id"]))).status_code, 400)
                with patch("partner_web.peer_client", side_effect=httpx.ConnectError("offline")) as connect:
                    self.assertEqual((await client.post("/workspace/send", json=dict(invite, investor_id=zhou["id"]))).status_code, 502)
                    self.assertEqual((await client.post("/workspace/send", json=dict(invite, investor_id=lin["id"]))).status_code, 400)
                    await client.post("/workspace/retry", json={"id": invite["id"]})
                    self.assertEqual([call.args[0] for call in connect.call_args_list], [endpoints[zhou["id"]]] * 2)
