import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

import clarifications
import desk_cohort
from discovery_store import database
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

    async def ask(self, text="改写组和只看成品组，第30天回访差多少？", group="both", key=None):
        key = key or self.key
        fields = dict(id=key, request_id=str(uuid4()), text=text)
        sent = await self.post("send", **fields)
        self.assertEqual(sent, await self.post("send", **fields))
        with patch("clarifications.model_json", return_value={"group": group, "reason": "核对回访记录。"}) as assess:
            self.assertTrue(desk_cohort.respond(self.data))
        model_input = assess.call_args.args[1]
        self.assertEqual(model_input["当前问题"], text)
        self.assertNotIn("returned_day_30", str(model_input))
        return sent["questions"][-1]["seq"]

    async def test_each_venue_entry_starts_fresh_and_old_link_keeps_the_chat(self):
        async def enter():
            response = await self.founder.get("/venue/desk-2")
            self.assertEqual(response.headers["cache-control"], "no-store")
            entry = httpx.URL(response.headers["location"]).params["entry"]
            return entry, await self.post("open", entry=entry)

        first_entry, first = await enter()
        seq = await self.ask(key=first["id"])
        await self.post("decide", id=first["id"], seq=seq, decision="declined")
        second_entry, new = await enter()
        self.assertNotEqual(first_entry, second_entry)
        self.assertNotEqual(first["id"], new["id"])
        self.assertEqual(new["questions"], [])
        self.assertEqual(new, await self.post("open", entry=second_entry))
        saved = await self.post("open", entry=first_entry)
        self.assertEqual(saved["questions"][-1]["phase"], "declined")
        self.assertEqual(len(saved["opening"]), 2)

    async def test_refusal_private_access_and_stale_approval(self):
        with patch("desk_cohort.aggregate") as read:
            seq = await self.ask()
            public = await self.table(self.key)
            self.assertFalse(public["is_owner"])
            q = public["questions"][0]
            self.assertEqual(q["phase"], "waiting")
            self.assertFalse({"group","reason","summary","error"} & q.keys())
            await self.guest.post("/workspace/cohort-open", json={})
            for op in ("decide", "next", "send", "retry"):
                attempt = await self.guest.post("/workspace/cohort-"+op, json={"id":self.key, "seq":seq, "decision":"approved"})
                self.assertEqual(attempt.status_code, 403)
            with patch("clarifications.model_json") as model:
                await self.post("decide", id=self.key, seq=seq, decision="declined")
                self.assertFalse(desk_cohort.respond(self.data))
                model.assert_not_called()
            other = await self.ask("只看首次改写的家庭呢？", "edited")
            attempt = await self.founder.post("/workspace/cohort-decide", json={"id":self.key, "seq":seq, "decision":"approved"})
            self.assertEqual(attempt.status_code, 400)
            self.assertFalse(desk_cohort.respond(self.data))
            read.assert_not_called()
            await self.post("decide", id=self.key, seq=other, decision="declined")
        new = await self.post("next", id=self.key)
        self.assertEqual(new, await self.post("next", id=self.key))
        self.assertEqual(new["questions"], [])

    async def test_source_scope_two_samples_and_single_delivery(self):
        key = self.key
        for group, expected in [("both", [40, 12]), ("edited", [13])]:
            with patch("desk_cohort.aggregate", wraps=desk_cohort.aggregate) as read:
                seq = await self.ask(group=group, key=key)
                decision = dict(id=key, seq=seq, decision="approved")
                a, b = await asyncio.gather(self.post("decide", **decision), self.post("decide", **decision))
                self.assertEqual(a, b)
                q = a["questions"][-1]
                self.assertEqual((q["phase"], q["group"]), ("retrieve", group))
                read.assert_not_called()
                self.assertTrue(desk_cohort.respond(self.data))
                self.assertNotIn("summary", (await self.table(key))["questions"][-1])
                with patch("clarifications.model_json", return_value={"message":"这是本次匿名统计。"}) as model:
                    self.assertTrue(desk_cohort.respond(self.data))
                    self.assertFalse(desk_cohort.respond(self.data))
                public = (await self.table(key))["questions"][-1]
                self.assertEqual(public["answer"], "这是本次匿名统计。")
                self.assertEqual([row["returned"] for row in public["summary"]], expected)
                self.assertEqual(public["summary"], model.call_args.args[1]["批准的统计"])
                self.assertEqual(model.call_args.args[1]["问题"], public["text"])
                await self.post("decide", **decision)
                self.assertFalse(desk_cohort.respond(self.data))
                read.assert_called_once()
            key = (await self.post("next", id=key))["id"]

    async def test_model_failure_restart_and_retry(self):
        seq = await self.ask()
        await self.post("decide", id=self.key, seq=seq, decision="approved")
        async def wait_for(predicate):
            async with asyncio.timeout(3):
                while True:
                    state = (await self.founder.get("/workspace/cohort-session", params={"id":self.key})).json()
                    if predicate(state["questions"][-1]):
                        return
                    await asyncio.sleep(.02)
        with patch("desk_cohort.aggregate", wraps=desk_cohort.aggregate) as read, patch(
            "clarifications.model_json", side_effect=[clarifications.ModelReplyError("timeout", "模型请求超时"),
                                                     {"message":"核对完成。"}]):
            async with self.app.router.lifespan_context(self.app):
                await wait_for(lambda q: q["error"] == "模型请求超时")
            async with self.app.router.lifespan_context(self.app):
                await self.post("retry", id=self.key, seq=seq)
                await wait_for(lambda q: q["answer"] == "核对完成。")
            read.assert_called_once()
        self.assertEqual(len((await self.table(self.key))["questions"]), 1)

    async def test_no_evidence_and_retry_assessment(self):
        q = (await self.post("send", id=self.key, request_id=str(uuid4()), text="产品做什么？"))["questions"][0]
        with patch("desk_cohort.aggregate") as read, patch("clarifications.model_json", side_effect=[
            {"group":"unknown"}, {"group":"none", "message":"给家庭制作绘本。"}]):
            desk_cohort.respond(self.data)
            await self.post("retry", id=self.key, seq=q["seq"])
            desk_cohort.respond(self.data)
            read.assert_not_called()
        self.assertEqual((await self.table(self.key))["questions"][0]["answer"], "给家庭制作绘本。")

    async def test_existing_pending_and_shared_sessions_survive_restart(self):
        pending, shared = str(uuid4()), str(uuid4())
        with database(self.data) as db:
            owner = db.execute("SELECT owner FROM desk_two_sessions WHERE id=?", (self.key,)).fetchone()[0]
            db.execute("INSERT INTO desk_two_sessions(id,owner,sample) VALUES(?,?,0)", (pending,owner))
            db.execute("INSERT INTO desk_two_sessions(id,owner,sample,decision,summary) VALUES(?,?,0,'approved','[]')",
                       (shared,owner))
            db.execute("INSERT INTO desk_two_turns(session,request_id,founder,investor) VALUES(?,'old','旧发言','旧回信')",
                       (shared,))
            desk_cohort.initialize(db)
            desk_cohort.initialize(db)
        state = (await self.table(pending))["questions"]
        self.assertEqual(len(state), 1)
        self.assertTrue(state[0]["opening"])
        await self.post("decide", id=pending, seq=state[0]["seq"], decision="declined")
        history = (await self.table(shared))["legacy"]
        self.assertEqual(history["turns"][0]["investor"], "旧回信")
