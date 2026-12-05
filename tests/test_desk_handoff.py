import asyncio
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

import clarifications
import desk_handoff
from partner_web import Instance, workspace


REVIEW = {"decision":"暂缓见面", "reason":"第二家试点来自售后工程师的引荐，设备商是否会持续参与还有待确认。"}


class FirstDeskTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = Instance("演示", "", "http://test", "", data)
        self.app = workspace(self.config, 8765)
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test",
            headers={"X-Workspace-Action": "1"}))

    async def post(self, op, **payload):
        response = await self.client.post("/workspace/desk-" + op, json=payload)
        response.raise_for_status()
        return response.json()

    async def result(self, key):
        async with asyncio.timeout(5):
            while True:
                response = await self.client.get("/workspace/desk-session", params={"session":key})
                room = response.json()
                if room["state"] in {"ready", "error"}:
                    return room
                await asyncio.sleep(.015)

    async def test_unread_delegation_and_background_work_survive_reopening(self):
        rec = "两家试点能不能带来设备商渠道？"
        question = "第一家试点是怎么认识你们的？"
        answer = "第一家是自己谈的，第二家是设备商的售后工程师帮忙引荐的。"
        followup = "那位售后工程师后来又引荐过其他工厂吗？"
        model = self.enterContext(patch("clarifications.model_json", side_effect=[
            {"message":rec}, {"question":question}, {"ids":["2"],"message":answer}, {"supported":True},
            {"question":followup}, {"ids":[3],"message":desk_handoff.SHARED[1]}, REVIEW]))
        async with self.app.router.lifespan_context(self.app):
            self.assertTrue((await self.client.get("/workspace/venue")).json()["first_desk"]["unread"])
            self.assertEqual((await self.client.post("/workspace/desk-handoff", json={})).status_code, 400)
            parent = await self.post("open")
            parent = await self.result(parent["id"])
            first, duplicate = await asyncio.gather(self.post("handoff"), self.post("handoff"))
            self.assertEqual(first["id"], duplicate["id"])
            child = await self.result(first["id"])
            self.assertEqual(child["parent_id"], parent["id"])
            self.assertEqual([(m["role"], m["text"]) for m in child["messages"]],
                             [("investor", question), ("founder", answer),
                              ("investor", followup), ("founder", desk_handoff.SHARED[1])])
            self.assertEqual(model.call_count, 7)
            checked = [c["label"] for c in child["messages"][1]["calls"]]
            self.assertEqual(checked, ["读取桌内问答", "查阅获准原话", "整理授权答复", "核对答复依据"])
            self.assertNotIn("核对答复依据", [c["label"] for c in child["messages"][3]["calls"]])
            self.assertEqual(child["activity"], {})
            calls = [call.args[1] for call in model.call_args_list]
            handed_over = calls[1]["交接"]
            self.assertEqual(handed_over["原会话的推荐理由"], rec)
            for field, value in desk_handoff.CASE.items():
                self.assertEqual(handed_over[field], value)
            self.assertEqual(calls[4]["桌内对话"][-1]["text"], answer)
            for payload in (calls[2], calls[3], calls[5], child):
                self.assertNotIn(rec, str(payload))
                self.assertNotIn(desk_handoff.CASE["投资人私下的投资逻辑"], str(payload))
            self.assertNotIn(desk_handoff.SHARED[1], str(calls[4]))
            self.assertEqual(calls[5]["桌内对话"][-1]["text"], followup)
            self.assertEqual([turn["text"] for turn in calls[6]["本桌实际对话"]], [question, answer, followup, desk_handoff.SHARED[1]])
            self.assertNotIn(desk_handoff.SHARED[2], str(calls[6]))
            self.assertTrue(child["private_notice"]["unread"])

        restarted = workspace(self.config, 8765)
        async with restarted.router.lifespan_context(restarted), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=restarted), base_url="http://test",
                headers={"X-Workspace-Action": "1"}) as client:
            venue = (await client.get("/workspace/venue")).json()
            self.assertTrue(venue["first_desk"]["unread"])
            self.assertNotIn(rec, str(venue))
            self.assertEqual((await client.post("/workspace/desk-open", json={})).json()["child_id"], child["id"])
            self.assertEqual((await client.get("/workspace/desk-session", params={"session":child["id"]})).json(), child)
            self.assertEqual(model.call_count, 7)

    async def test_each_entry_has_its_own_recommendation_and_handoff(self):
        async def enter():
            response = await self.client.get("/venue/desk-1")
            self.assertTrue(response.is_redirect)
            self.assertEqual(response.headers["cache-control"], "no-store")
            return httpx.URL(response.headers["location"]).params["run"]

        def model(instructions, payload, **kwargs):
            if "本桌实际对话" in payload:
                return REVIEW
            if "交接" in payload:
                return {"question":"试点是谁引荐的？"}
            if "获准原话" in payload:
                return {"ids":[]}
            return {"message":"可以了解设备商的引荐进展。"}

        self.enterContext(patch("clarifications.model_json", side_effect=model))
        async with self.app.router.lifespan_context(self.app):
            first = await enter()
            await asyncio.gather(self.post("open", id=first), self.post("open", id=first))
            first_private = await self.result(first)
            self.assertEqual(len(first_private["messages"]), 1)
            first_table = await self.post("handoff", id=first)
            first_history = await self.result(first_table["id"])
            second = await enter()
            self.assertNotEqual(first, second)
            await self.post("open", id=second)
            second_private = await self.result(second)
            self.assertIsNone(second_private["child_id"])
            self.assertEqual([m["event"] for m in second_private["messages"]], ["opening"])
            self.assertEqual(await self.post("open", id=second), second_private)
            second_table = await self.post("handoff", id=second)
            self.assertNotEqual(second_table["id"], first_table["id"])
            self.assertEqual(second_table["parent_id"], second)
            self.assertEqual((await self.post("open", id=first))["child_id"], first_table["id"])
            self.assertEqual(await self.result(first_table["id"]), first_history)
            self.assertEqual(len((await self.result(second_table["id"]))["messages"]), 4)

    async def test_legacy_question_resumes_and_failed_followup_retries_only_that_turn(self):
        key = str(uuid4())
        with sqlite3.connect(self.config.data / "profile.sqlite") as db:
            db.executemany("""INSERT INTO desk_one_sessions(id,parent_id,context,state,message,question)
                              VALUES(?,?,?,'ready',?,?)""", [
                (desk_handoff.PARENT, None, json.dumps(desk_handoff.CASE), "值得一聊", ""),
                (key, desk_handoff.PARENT, json.dumps(desk_handoff.CASE), "已准备好", "试点是怎么来的？")])
            desk_handoff.initialize(db)
        model = self.enterContext(patch("clarifications.model_json", side_effect=[
            {"ids":[2], "message":"两家工厂都签约付费了。"}, {"supported":False}, clarifications.ModelReplyError("timeout", "模型超时"), {"question":"谁负责部署？"}, {"ids":[4],"message":desk_handoff.SHARED[2]}, REVIEW]))
        async with self.app.router.lifespan_context(self.app):
            failed = await self.result(key)
            self.assertEqual((failed["state"], failed["error"]), ("error","模型超时"))
            self.assertEqual([m["text"] for m in failed["messages"]], ["试点是怎么来的？",desk_handoff.SHARED[0]])
            await self.post("retry", id=key)
            ready = await self.result(key)
            self.assertEqual(ready["state"], "ready")
            self.assertEqual(len(ready["messages"]), 4)
            self.assertEqual(model.call_count, 6)

    async def test_composer_in_both_rooms_and_unapproved_facts(self):
        model = self.enterContext(patch("clarifications.model_json", side_effect=[
            {"message":"可以问问谁在引荐。"}, {"message":"我会先了解渠道。"},
            {"question":"工厂从哪里来的？"}, {"ids":[2],"message":desk_handoff.SHARED[0]}, {"question":"第二家谁部署？"}, {"ids":[4],"message":desk_handoff.SHARED[2]},
            REVIEW, {"ids":[99]}, {"ids":[]}, REVIEW]))
        async with self.app.router.lifespan_context(self.app):
            parent = await self.post("open")
            await self.result(parent["id"])
            private = "这只是我的私下备注。"
            await self.post("send", id=parent["id"], request_id=str(uuid4()), text=private)
            notes = await self.result(parent["id"])
            self.assertEqual(notes["messages"][-1]["text"], "我会先了解渠道。")
            child = await self.post("handoff")
            await self.result(child["id"])
            key = child["id"]
            post = dict(id=key, request_id=str(uuid4()), text="具体客户名单能分享吗？", quote="第二家谁部署？")
            await asyncio.gather(self.post("send", **post), self.post("send", **post))
            failed = await self.result(key)
            self.assertEqual(failed["state"], "error")
            self.assertEqual(len(failed["messages"]), 5)
            await self.post("retry", id=key)
            final = await self.result(key)
            self.assertEqual(len(final["messages"]), 6)
            self.assertEqual(final["messages"][-2]["quote"], post["quote"])
            self.assertIn("没有获准", final["messages"][-1]["text"])
            self.assertNotIn(private, str(model.call_args_list[-2].args[1]))
            self.assertNotIn(private, str(final))
            self.assertEqual(model.call_args.args[1]["本桌实际对话"][-1]["text"], final["messages"][-1]["text"])
            inbox = await self.result(parent["id"])
            self.assertEqual(sum(m["event"] == "meeting-review" for m in inbox["messages"]), 1)

    async def test_review_is_unread_while_model_is_working(self):
        started, finish = threading.Event(), threading.Event()

        def review(*args, **kwargs):
            started.set()
            if not finish.wait(4):
                raise TimeoutError("未能读取思考状态")
            return REVIEW

        replies = iter([{"message":"我找到一位创业者。"}, {"question":"试点是怎么来的？"},
                        {"ids":[2],"message":desk_handoff.SHARED[0]}, {"question":"第二家怎么部署？"},
                        {"ids":[4],"message":desk_handoff.SHARED[2]}])

        def model(*args, **kwargs):
            if "本桌实际对话" in args[1]:
                return review(*args, **kwargs)
            return next(replies)

        self.enterContext(patch("clarifications.model_json", side_effect=model))
        async with self.app.router.lifespan_context(self.app):
            parent = await self.post("open")
            await self.result(parent["id"])
            child = await self.post("handoff")
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                table = (await self.client.get("/workspace/desk-session", params={"session":child["id"]})).json()
                thinking = table["private_notice"]
                self.assertEqual((thinking["state"], thinking["unread"]), ("thinking", 1))
                self.assertEqual(thinking["activity"], table["activity"])
                self.assertEqual(table["activity"]["calls"][-1], {"tool":"DeepSeek", "label":"判断是否值得见面"})
                self.assertEqual(len(table["messages"]), 4)
                read = await self.post("read", id=parent["id"], revision=thinking["revision"])
                self.assertFalse(read["private_notice"]["unread"])
            finally:
                finish.set()
            ready = await self.result(child["id"])
            notice = ready["private_notice"]
            self.assertEqual((notice["state"], notice["unread"]), ("ready", 1))
            self.assertGreater(notice["revision"], thinking["revision"])
            late = await self.post("read", id=parent["id"], revision=thinking["revision"])
            self.assertTrue(late["private_notice"]["unread"])
            inbox = await self.post("read", id=parent["id"], revision=notice["revision"])
            reviews = [m for m in inbox["messages"] if m["event"] == "meeting-review"]
            self.assertEqual([m["text"] for m in reviews], ["暂缓见面。"+REVIEW["reason"]])
            reopened = await self.post("open", session=child["id"])
            self.assertFalse(reopened["private_notice"]["unread"])
            self.assertFalse(any(m["event"] == "meeting-review" for m in reopened["messages"]))

    async def test_opening_a_completed_old_table_generates_one_private_review(self):
        key = str(uuid4())
        with sqlite3.connect(self.config.data / "profile.sqlite") as db:
            for session_id, parent_id in ((desk_handoff.PARENT, None), (key, desk_handoff.PARENT)):
                db.execute("INSERT INTO desk_one_sessions(id,parent_id,context,state) VALUES(?,?,?,'ready')",
                           (session_id, parent_id, json.dumps(desk_handoff.CASE)))
            db.executemany("INSERT INTO desk_one_messages(session_id,event,role,text) VALUES(?,?,?,?)", [
                (desk_handoff.PARENT, "opening", "investor", "项目推荐"),
                (key, "opening", "investor", "谁介绍的？"), (key, "reply:2", "founder", desk_handoff.SHARED[0])])
        model = self.enterContext(patch("clarifications.model_json", side_effect=[
            clarifications.ModelReplyError("timeout", "判断超时"), {**REVIEW, "decision":"值得见"}]))
        async with self.app.router.lifespan_context(self.app):
            await self.post("open", session=key)
            failed = await self.result(key)
            self.assertEqual(failed["private_notice"]["state"], "error")
            await self.post("retry", id=key)
            await self.result(key)
            inbox = await self.post("open", id=desk_handoff.PARENT)
            self.assertEqual(inbox["private_notice"]["preview"], "值得见。"+REVIEW["reason"])
            self.assertEqual(len(inbox["messages"]), 2)
            self.assertEqual(model.call_count, 2)

    async def test_visible_table_delivers_each_full_message_before_next_model_call(self):
        data = self.config.data
        model = self.enterContext(patch("clarifications.model_json", side_effect=[
            {"message":"值得先了解试点。"}, {"question":"试点哪里来的？"},
            {"ids":[2],"message":desk_handoff.SHARED[0]}, {"question":"第二家是谁部署的？"},
            {"ids":[4],"message":desk_handoff.SHARED[2]}, REVIEW]))
        await self.post("open")
        self.assertTrue(desk_handoff.run_next(data))
        table = await self.post("handoff", watch=True)
        key, previous = table["id"], 0
        for count in range(2, 6):
            self.assertTrue(desk_handoff.run_next(data))
            current = desk_handoff.session(data, key)
            delivered = current["messages"][-1]["seq"]
            self.assertEqual(current["awaiting_seq"], delivered)
            self.assertEqual(current["activity"], {})
            await self.post("observe", id=key, shown=previous)
            self.assertFalse(desk_handoff.run_next(data))
            self.assertEqual(model.call_count, count)
            self.assertIsNone(desk_handoff.session(data, key)["private_notice"])
            acknowledged = await self.post("observe", id=key, shown=delivered)
            self.assertEqual(acknowledged["awaiting_seq"], 0)
            previous = delivered
        self.assertTrue(desk_handoff.run_next(data))
        self.assertEqual(desk_handoff.session(data, key)["private_notice"]["state"], "ready")
        self.assertEqual(model.call_count, 6)

    async def test_closed_table_continues_when_its_view_lease_expires(self):
        data = self.config.data
        self.enterContext(patch("clarifications.model_json", side_effect=[
            {"message":"建议了解渠道。"}, {"question":"谁介绍试点的？"}, {"ids":[]}]))
        await self.post("open")
        desk_handoff.run_next(data)
        key = (await self.post("handoff", watch=True))["id"]
        desk_handoff.run_next(data)
        self.assertFalse(desk_handoff.run_next(data))
        with sqlite3.connect(data / "profile.sqlite") as db:
            db.execute("UPDATE desk_one_sessions SET view_until=0 WHERE id=?", (key,))
        self.assertTrue(desk_handoff.run_next(data))
        result = desk_handoff.session(data, key)
        self.assertEqual([m["role"] for m in result["messages"]], ["investor","founder"])
        self.assertEqual(result["awaiting_seq"], 0)

    async def test_connection_retry_repeats_only_failed_model_step(self):
        data = self.config.data
        checked = "第二家是工程师引荐的。"
        error = clarifications.ModelReplyError("api_error", "连接被重置", retryable=True)
        model = self.enterContext(patch("clarifications.model_json", side_effect=[
            {"message":"推荐。"}, {"question":"谁介绍的？"}, {"ids":[2], "message":checked},
            error, {"supported":True}]))
        await self.post("open")
        desk_handoff.run_next(data)
        key = (await self.post("handoff"))["id"]
        desk_handoff.run_next(data)
        desk_handoff.run_next(data)
        turns = desk_handoff.session(data, key)["messages"]
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[-1]["text"], checked)
        calls = turns[-1]["calls"][-2:]
        self.assertEqual([call["label"] for call in calls], ["核对答复依据", "核对答复依据"])
        self.assertEqual((calls[0]["error"], calls[1]["detail"]), ("连接被重置", "自动重试"))
        self.assertEqual(model.call_args_list[-2], model.call_args_list[-1])

    async def test_second_connection_failure_is_actionable_and_does_not_publish_a_reply(self):
        data = self.config.data
        error = clarifications.ModelReplyError("api_error", "代理连接失败。", retryable=True)
        model = self.enterContext(patch("clarifications.model_json", side_effect=[error,error]))
        key = (await self.post("open"))["id"]
        desk_handoff.run_next(data)
        room = desk_handoff.session(data, key)
        self.assertEqual(room["state"], "error")
        self.assertIn("代理连接失败", room["error"])
        self.assertIn("自动重试", room["error"])
        self.assertEqual(room["messages"], [])
        self.assertEqual(model.call_count, 2)
