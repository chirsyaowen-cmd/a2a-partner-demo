import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from uuid import uuid4

import httpx
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import get_message_text, new_text_message
from a2a.types import ListTasksRequest, Role, SendMessageRequest

from invitation_demo import SKILL, WAITING, candidate_app


class InvitationDeliveryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch("reception.propose", return_value={"action":"handoff", "text":"已收到邀约。"}))

    async def test_retry_after_restart_returns_original_waiting_invitation(self):
        invite_id = str(uuid4())
        body = "我想找懂硬件的技术合伙人，愿意聊聊吗？"
        base = "http://127.0.0.1:8765"
        received_ids = []
        with tempfile.TemporaryDirectory() as directory:
            for _ in range(2):
                app = candidate_app(Path(directory), 8765)
                async with app.router.lifespan_context(app), httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url=base,
                ) as http:
                    card = await A2ACardResolver(http, base).get_agent_card()
                    self.assertIn(SKILL, [s.id for s in card.skills])
                    client = await create_client(card, client_config=ClientConfig(httpx_client=http, streaming=False))
                    try:
                        message = new_text_message(body, context_id=invite_id, role=Role.ROLE_USER)
                        events = [e async for e in client.send_message(SendMessageRequest(message=message))]
                        self.assertEqual(len(events), 1)
                        task = events[0].task
                        self.assertEqual(task.status.state, WAITING)
                        received_ids.append(task.id)
                        inbox = await client.list_tasks(ListTasksRequest(history_length=1))
                        self.assertEqual([t.id for t in inbox.tasks], [task.id])
                        self.assertEqual(get_message_text(inbox.tasks[0].history[0]), body)
                    finally:
                        await client.close()
        self.assertEqual(received_ids[0], received_ids[1])
