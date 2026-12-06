import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

import clarifications
import desk_cohort
from partner_web import Instance, workspace


class SecondDeskTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = workspace(Instance("演示", "", "http://test", "", self.data), 8765)
        self.app = app
        options = dict(transport=httpx.ASGITransport(app=app), base_url="http://test",
                       headers={"X-Workspace-Action":"1"})
        self.founder = await self.enterAsyncContext(httpx.AsyncClient(**options))
        self.guest = await self.enterAsyncContext(httpx.AsyncClient(**options))
        self.key = (await self.post("open"))["id"]

    async def post(self, op, **payload):
        response = await self.founder.post("/workspace/cohort-" + op, json=payload)
        response.raise_for_status()
        return response.json()

    async def table(self, key):
        return (await self.guest.get("/workspace/cohort-session", params={"id":key})).json()

    async def test_each_venue_entry_starts_fresh_and_old_link_keeps_the_chat(self):
        async def enter():
            response = await self.founder.get("/venue/desk-2")
            self.assertEqual(response.headers["cache-control"], "no-store")
            entry = httpx.URL(response.headers["location"]).params["entry"]
            return entry, await self.post("open", entry=entry)

        entry, first = await enter()
        old = await self.post("decide", id=first["id"], decision="approved")
        with patch("clarifications.model_json", return_value={"message": "两组原来的使用习惯是否相似？"}):
            self.assertTrue(desk_cohort.respond(self.data))
        second_entry, new = await enter()
        self.assertNotEqual(entry, second_entry)
        self.assertNotEqual(old["id"], new["id"])
        self.assertEqual((new["decision"], new["summary"], new["turns"]), ("pending", None, []))
        self.assertEqual(new, await self.post("open", entry=second_entry))
        replay = await self.founder.get("/venue/desk-2", params={"session": old["id"]})
        self.assertEqual(httpx.URL(replay.headers["location"]).params["session"], old["id"])
        history = await self.table(old["id"])
        self.assertEqual(history["summary"], old["summary"])
        self.assertEqual(history["turns"][0]["investor"], "两组原来的使用习惯是否相似？")

    async def test_refusal_private_access_and_rounds(self):
        self.assertTrue((await self.founder.get("/venue/desk-2")).is_redirect)
        with patch("desk_cohort.aggregate") as read, patch("clarifications.model_json") as model:
            state = await self.table(self.key)
            self.assertIsNone(state["summary"])
            self.assertFalse(state["is_founder"])
            await self.guest.post("/workspace/cohort-open", json={})
            for op in ("decide", "next", "send", "retry"):
                attempt = await self.guest.post("/workspace/cohort-"+op, json={"id":self.key,"decision":"approved"})
                self.assertEqual(attempt.status_code, 403)
            await self.post("decide", id=self.key, decision="declined")
            self.assertEqual((await self.table(self.key))["decision"], "declined")
            self.assertFalse(desk_cohort.respond(self.data))
            read.assert_not_called()
            model.assert_not_called()
        conflict = await self.founder.post("/workspace/cohort-decide", json={"id":self.key,"decision":"approved"})
        self.assertEqual(conflict.status_code, 400)
        new = await self.post("next", id=self.key)
        self.assertEqual(new, await self.post("next", id=self.key))
        self.assertEqual(new, await self.post("open"))
        self.assertIsNone(new["summary"])
        self.assertEqual(new["turns"], [])

    async def test_approval_queries_once_and_model_reads_shared_results(self):
        first, second = "改写组回访更多，哪些家庭一开始就更愿意改写？", "两组接近，还观察到什么区别？"
        replies = [{"message":first},{"message":"你说有访谈，愿意谈谈观察到的原因吗？"},{"message":second}]
        with patch("desk_cohort.aggregate", wraps=desk_cohort.aggregate) as query, patch("clarifications.model_json", side_effect=replies) as model:
            a, b = await asyncio.gather(*(self.post("decide", id=self.key, decision="approved") for _ in range(2)))
            self.assertEqual(a, b)
            self.assertEqual(query.call_count, 1)
            self.assertEqual(a["summary"], [dict(group="首次改写故事", households=100, returned=40, rate=40),
                                           dict(group="只看成品", households=100, returned=12, rate=12)])
            self.assertTrue(desk_cohort.respond(self.data))
            self.assertEqual((await self.table(self.key))["turns"][0]["investor"], first)
            req = dict(id=self.key, request_id=str(uuid4()), text="我们访谈过家长。")
            sent = await self.post("send", **req)
            self.assertEqual(await self.post("send", **req), sent)
            self.assertTrue(desk_cohort.respond(self.data))
            other = (await self.post("next", id=self.key))["id"]
            await self.post("decide", id=other, decision="approved")
            self.assertTrue(desk_cohort.respond(self.data))
            self.assertFalse(desk_cohort.respond(self.data))
            for key, count, expected, args in [(self.key,40,first,0), (other,13,second,2)]:
                public = await self.table(key)
                self.assertEqual(public["summary"][0]["returned"], count)
                self.assertEqual(public["turns"][0]["investor"], expected)
                actual = model.call_args_list[args].args[1]
                self.assertEqual(actual["本桌收到的匿名统计"], public["summary"])
                self.assertEqual(actual["后续桌上发言"], [])
                self.assertNotIn("returned_day_30", str(actual))
                self.assertNotIn("sample", public)
            self.assertEqual(model.call_args_list[1].args[1]["后续桌上发言"][-1]["创始人"], req["text"])

    async def test_saved_summary_survives_failed_model_and_retries(self):
        before = await self.post("decide", id=self.key, decision="approved")
        async def finish():
            async with asyncio.timeout(3):
                while True:
                    latest = await self.table(self.key)
                    last = latest["turns"][-1]
                    if last["error"] or last["investor"]:
                        return last
                    await asyncio.sleep(.02)
        with patch("clarifications.model_json", side_effect=[clarifications.ModelReplyError("timeout","模型请求超时"), {"message":"回访差距值得追问，之前的使用习惯呢？"}]):
            async with self.app.router.lifespan_context(self.app):
                self.assertEqual((await finish())["error"], "模型请求超时")
            async with self.app.router.lifespan_context(self.app):
                await self.post("retry", id=self.key, seq=before["turns"][0]["seq"])
                self.assertIn("回访差距", (await finish())["investor"])
        after = await self.table(self.key)
        self.assertEqual(len(after["turns"]), 1)
        self.assertEqual(after["summary"], before["summary"])
