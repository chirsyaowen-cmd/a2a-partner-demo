import tempfile
import unittest
from contextlib import AsyncExitStack
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from partner_web import Instance, workspace
from screening import SKILL


class ScreeningTest(unittest.IsolatedAsyncioTestCase):
    async def test_card_consent_questions_and_current_mandate(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        founder_url, investor_url = "https://founder.example", "https://lin.example"
        founder = workspace(Instance("创业者", "", founder_url, "", root/"a", token="shared",
                                     investor_endpoints={"demo-lin-yue": investor_url}), 8770)
        investor = workspace(Instance("林玥", "创业者", investor_url, founder_url, root/"b", token="shared"), 8771)
        headers = {"X-Workspace-Action": "1"}
        real_client = httpx.AsyncClient
        remote_transport = httpx.ASGITransport(app=investor)
        async with AsyncExitStack() as stack:
            for app in (founder, investor):
                await stack.enter_async_context(app.router.lifespan_context(app))
            a = await stack.enter_async_context(real_client(base_url=founder_url, headers=headers,
                                                            transport=httpx.ASGITransport(app=founder)))
            b = await stack.enter_async_context(real_client(base_url=investor_url, headers=headers,
                                                            transport=remote_transport))
            stack.enter_context(patch("invitation_demo.httpx.AsyncClient",
                                      side_effect=lambda **kw: real_client(transport=remote_transport, **kw)))
            await a.post("/workspace/role", json={"participant_role": "founder"})
            await b.post("/workspace/role", json={"participant_role": "investor"})
            mandate = "要求完成产线验证"
            pref = {"previous": None, "preference": mandate, "screening_enabled": True}
            self.assertEqual((await b.post("/workspace/confirm-investor-preference", json=pref)).status_code, 200)
            card = (await b.get("/.well-known/agent-card.json")).json()
            self.assertIn(SKILL, [s["id"] for s in card["skills"]])
            self.assertNotIn(mandate, str(card))
            directory = (await a.post("/workspace/investor-directory", json={})).json()["matches"]
            self.assertTrue(directory[0]["can_screen"])
            first = {"id": str(uuid4()), "investor_id": "demo-lin-yue", "summary": "有意向书。"}
            question = {"status": "ask", "text": "完成产线验证了吗？"}
            with patch("screening.model_json", side_effect=[question, {"quote": "并未授权的内容"}]):
                result = await a.post("/workspace/screen", json=first)
                self.assertEqual(result.json(), question)
            with patch("screening.model_json", return_value={"status": "mismatch", "text": "当前要求完成验证。"}) as model:
                result = await a.post("/workspace/screen", json=dict(first, question=question["text"], answer="尚未验证。"))
                self.assertEqual(result.json()["status"], "mismatch")
                self.assertEqual(model.call_args.args[1]["投资偏好"], mandate)
            changed = dict(pref, previous=mandate, preference="有意向书也可以", previous_enabled=True)
            await b.post("/workspace/confirm-investor-preference", json=changed)
            with patch("screening.model_json", side_effect=[question, {"quote": "有意向书。"},
                       {"status": "fit", "text": "意向书符合委托。"}]) as model:
                result = await a.post("/workspace/screen", json=dict(first, id=str(uuid4())))
                self.assertEqual(result.json()["quote"], "有意向书。")
                self.assertEqual(result.json()["status"], "fit")
                last = model.call_args.args[1]
                self.assertEqual(last["投资偏好"], changed["preference"])
                self.assertEqual(last["项目与对话"]["answer"], "有意向书。")
            self.assertFalse((await a.get("/workspace")).json()["sent"])
            self.assertFalse((await b.get("/workspace")).json()["inbox"])
            await b.post("/workspace/confirm-investor-preference",
                         json=dict(changed, previous=changed["preference"], screening_enabled=False))
            self.assertEqual((await a.post("/workspace/screen", json=first)).status_code, 400)
            self.assertNotIn(SKILL, [s["id"] for s in (await b.get("/.well-known/agent-card.json")).json()["skills"]])
