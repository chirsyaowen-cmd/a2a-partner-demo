import tempfile
import unittest
from contextlib import AsyncExitStack
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from partner_web import Instance, meeting_agenda, workspace


class TwoWorkspacesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch("reception.propose", return_value={"action":"handoff", "text":"已收到邀约。"}))

    async def test_venue_and_workbench_share_the_instance(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Instance("创业者", "投资人", "https://a.example", "https://b.example",
                              Path(temp), password="pw")
            app = workspace(config, 8770)
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                base_url=config.public_url, transport=httpx.ASGITransport(app=app), auth=("owner", "pw")
            ) as client:
                for path in ("/", "/workbench"):
                    self.assertEqual((await client.get(path, auth=None)).status_code, 401)
                venue = await client.get("/")
                self.assertEqual(venue.status_code, 200)
                self.assertIn("林间创业路演日", venue.text)
                self.assertIn('href="/workbench"', venue.text)
                chat = await client.get("/assets/venue/chat.html", params={"mode":"live","desk":2})
                self.assertEqual(chat.status_code, 200)
                self.assertIn('id="messages"', chat.text)
                self.assertIn('id="composer"', chat.text)
                workbench = await client.get("/workbench")
                self.assertEqual(workbench.status_code, 200)
                self.assertIn('href="/">返回会场', workbench.text)
                self.assertEqual((await client.get("/workspace")).json()["name"], config.name)

    def test_agenda_quotes_only_delivered_questions(self):
        room = {"body": "想聊聊工厂试点", "reception": [], "questions": [
            {"id": "pilot", "author": "handoff", "answer": None, "question": "仅自己可见的补问"},
            {"id": "private", "author": "declined", "answer": "暂不讨论"},
        ], "messages": [
            {"event": "question:pilot", "text": "怎么评估试点效果？"},
            {"event": "question:private", "text": "可以提供具体数据吗？"},
            {"event": "answer:private", "text": "暂不讨论"},
        ]}
        self.assertEqual(meeting_agenda(room)[1]["quote"], "怎么评估试点效果？")
        room["messages"] = []
        self.assertEqual(meeting_agenda(room)[1]["quote"], "")

    async def test_investor_preference_confirmation_and_restart(self):
        initial = "看种子轮工业 AI，至少有一家付费试点，有制造业客户优先"
        updated = "关注有临床数据的医疗器械项目"
        action = "/workspace/confirm-investor-preference"
        first = {"preference": initial, "previous": None}
        with tempfile.TemporaryDirectory() as temp:
            config = Instance("阿远", "小林", "https://a.example", "https://b.example", Path(temp))
            for restart in (False, True):
                app = workspace(config, 8766)
                async with app.router.lifespan_context(app), httpx.AsyncClient(
                    base_url=config.public_url, transport=httpx.ASGITransport(app=app),
                    headers={"X-Workspace-Action": "1"},
                ) as client:
                    async def saved():
                        return (await client.get("/workspace")).json()["investor_preference"]

                    if restart:
                        self.assertEqual(await saved(), updated)
                        break
                    self.assertEqual((await client.post(action, json=first)).status_code, 403)
                    await client.post("/workspace/role", json={"participant_role": "investor"})
                    self.assertIsNone(await saved())
                    for invalid in (" ", 42, "x" * 2001):
                        response = await client.post(action, json={**first, "preference": invalid})
                        self.assertEqual(response.status_code, 400)
                    for _ in range(2):
                        self.assertEqual((await client.post(action, json=first)).status_code, 200)
                    self.assertEqual(await saved(), initial)
                    response = await client.post(action, json={"preference": updated, "previous": initial})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual((await client.post(action, json=first)).status_code, 409)
                    await client.post("/workspace/role", json={"participant_role": "founder"})
                    self.assertIsNone(await saved())
                    self.assertEqual((await client.post(action, json=first)).status_code, 403)
                    await client.post("/workspace/role", json={"participant_role": "investor"})
                    self.assertEqual(await saved(), updated)

    async def test_participant_role_is_saved_per_workspace(self):
        base_a, base_b = "https://a.example", "https://b.example"
        headers = {"X-Workspace-Action": "1"}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config_a = Instance("阿远", "小林", base_a, base_b, root / "a", "first-pw")
            config_b = Instance("小林", "阿远", base_b, base_a, root / "b", "second-pw")

            for port, config, role in ((8766, config_a, "founder"), (8765, config_b, "investor")):
                app = workspace(config, port)
                async with app.router.lifespan_context(app), httpx.AsyncClient(
                    base_url=config.public_url, transport=httpx.ASGITransport(app=app),
                    auth=("owner", config.password),
                ) as client:
                    self.assertIsNone((await client.get("/workspace")).json()["participant_role"])
                    payload = {"participant_role": role}
                    self.assertEqual((await client.post("/workspace/role", json=payload)).status_code, 403)
                    response = await client.post("/workspace/role", headers=headers, json=payload, auth=None)
                    self.assertEqual(response.status_code, 401)
                    response = await client.post("/workspace/role", headers=headers, json=payload)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), payload)
                    invalid = await client.post("/workspace/role", headers=headers, json={"participant_role": "agent"})
                    self.assertEqual(invalid.status_code, 400)
                    self.assertEqual((await client.get("/workspace")).json()["participant_role"], role)
                    card = await client.get("/.well-known/agent-card.json", auth=None)
                    self.assertNotIn("participant_role", card.json())

            for port, config, role in ((8766, config_a, "founder"), (8765, config_b, "investor")):
                app = workspace(config, port)
                async with app.router.lifespan_context(app), httpx.AsyncClient(
                    base_url=config.public_url, transport=httpx.ASGITransport(app=app),
                    auth=("owner", config.password), headers=headers,
                ) as client:
                    self.assertEqual((await client.get("/workspace")).json()["participant_role"], role)
                    new_role = "investor" if role == "founder" else "founder"
                    response = await client.post("/workspace/role", json={"participant_role": new_role})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual((await client.get("/workspace")).json()["participant_role"], new_role)

    async def test_both_people_can_invite_and_decide_on_their_own_site(self):
        base_a, base_b = "https://a.example", "https://b.example"
        headers = {"X-Workspace-Action": "1"}
        question = "工厂试点现在用在哪条产线？"
        self.enterContext(patch("reception.propose", return_value={"action": "ask", "text": question}))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config_a = Instance("阿远", "小林", base_a, base_b, root/"a", "first-pw", "shared")
            config_b = Instance("小林", "阿远", base_b, base_a, root/"b", "second-pw", "shared")
            ids = {}
            for restart in (False, True):
                apps = {base_a: workspace(config_a, 8766), base_b: workspace(config_b, 8765)}
                online = {base_a, base_b}

                async def dispatch(request):
                    site = f"{request.url.scheme}://{request.url.host}"
                    if site not in online:
                        raise httpx.ConnectError("offline", request=request)
                    return await httpx.ASGITransport(app=apps[site]).handle_async_request(request)

                transport = httpx.MockTransport(dispatch)
                real_client = httpx.AsyncClient
                async with AsyncExitStack() as stack:
                    for app in apps.values():
                        await stack.enter_async_context(app.router.lifespan_context(app))
                    a = await stack.enter_async_context(real_client(base_url=base_a, transport=transport,
                        auth=("owner","first-pw"), headers=headers))
                    b = await stack.enter_async_context(real_client(base_url=base_b, transport=transport,
                        auth=("owner","second-pw"), headers=headers))
                    stack.enter_context(patch("invitation_demo.httpx.AsyncClient",
                        side_effect=lambda **kw: real_client(transport=transport, **kw)))
                    self.assertEqual((await a.get("/")).content, (await b.get("/")).content)
                    self.assertEqual((await b.get("/workspace", auth=("owner","first-pw"))).status_code, 401)
                    self.assertEqual((await a.post("/a2a")).status_code, 401)
                    card = (await a.get("/.well-known/agent-card.json", auth=None)).json()
                    self.assertEqual(card["supportedInterfaces"][0]["url"], base_a+"/a2a")
                    if not restart:
                        for sender, body in ((a,"硬件合作"),(b,"软件合作")):
                            key = str(uuid4())
                            ids[body] = key
                            if sender is a:
                                online.remove(base_b)
                                self.assertEqual((await a.post("/workspace/send",json={"id":key,"body":body})).status_code,502)
                                online.add(base_b)
                                self.assertEqual((await a.post("/workspace/retry",json={"id":key})).status_code,200)
                            self.assertEqual((await sender.post("/workspace/send",json={"id":key,"body":body})).status_code,200)
                        for receiver, other, body, person, choice in (
                            (b,a,"硬件合作","阿远","接受"),(a,b,"软件合作","小林","拒绝")
                        ):
                            inbox = (await receiver.get("/workspace")).json()["inbox"]
                            self.assertEqual([(r["body"],r["person"]) for r in inbox],[(body,person)])
                            self.assertNotIn("agenda", inbox[0])
                            payload = {"id":inbox[0]["id"],"choice":choice}
                            self.assertEqual((await other.post("/workspace/reply",json=payload)).status_code,400)
                            self.assertEqual((await receiver.post("/workspace/reply",json=payload)).status_code,200)
                    for owner, key, outcome in ((a,ids["硬件合作"],"已接受"),(b,ids["软件合作"],"已拒绝")):
                        self.assertEqual((await owner.post("/workspace/refresh",json={"id":key})).status_code,200)
                        sent = (await owner.get("/workspace")).json()["sent"]
                        self.assertEqual([(r["id"],r["state"]) for r in sent],[(key,outcome)])
                        receiver = b if owner is a else a
                        received = (await receiver.get("/workspace")).json()["inbox"][0]
                        if outcome == "已接受":
                            agenda = received["agenda"]
                            self.assertEqual(sent[0]["agenda"], agenda)
                            self.assertEqual([step["minutes"] for step in agenda], [5, 15, 5])
                            self.assertEqual(agenda[0]["quote"], received["body"])
                            self.assertEqual(agenda[1]["quote"], question)
                        else:
                            self.assertNotIn("agenda", received)
                            self.assertNotIn("agenda", sent[0])
