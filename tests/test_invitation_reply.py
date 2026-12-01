import asyncio
import tempfile
import unittest
from unittest.mock import patch
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import new_text_message
from a2a.types import GetTaskRequest, ListTasksRequest, Role, SendMessageRequest, TaskState

from invitation_demo import WAITING, candidate_app, reply_locally


@asynccontextmanager
async def connect(data):
    app = candidate_app(data, 8765)
    base = "http://127.0.0.1:8765"
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=base
    ) as http:
        card = await A2ACardResolver(http, base).get_agent_card()
        client = await create_client(card, client_config=ClientConfig(httpx_client=http, streaming=False))
        try:
            yield client
        finally:
            await client.close()


async def send(client, invite_id):
    message = new_text_message("一起做硬件吗？", context_id=invite_id, role=Role.ROLE_USER)
    events = [event async for event in client.send_message(SendMessageRequest(message=message))]
    return events[0].task


class InvitationReplyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch("reception.propose", return_value={"action":"handoff", "text":"已收到邀约。"}))

    async def test_both_answers_survive_restart_and_resend(self):
        for answer, expected in (("接受", TaskState.TASK_STATE_COMPLETED), ("拒绝", TaskState.TASK_STATE_REJECTED)):
            with self.subTest(answer=answer), tempfile.TemporaryDirectory() as directory:
                data, invite_id = Path(directory), str(uuid4())
                async with connect(data) as client:
                    original = await send(client, invite_id)
                reply_locally(data, original.id, answer)
                reply_locally(data, original.id, answer)
                async with connect(data) as client:
                    status = await client.get_task(GetTaskRequest(id=original.id))
                    self.assertEqual(status.status.state, expected)
                    resent = await send(client, invite_id)
                    self.assertEqual((resent.id, resent.status.state), (original.id, expected))
                    inbox = await client.list_tasks(ListTasksRequest(status=WAITING))
                    self.assertEqual(inbox.total_size, 0)

    async def test_competing_answers_produce_one_outcome(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            async with connect(data) as client:
                task = await send(client, str(uuid4()))
                outcomes = await asyncio.gather(
                    *(asyncio.to_thread(reply_locally, data, task.id, choice) for choice in ("接受", "拒绝")),
                    return_exceptions=True,
                )
                self.assertEqual(sum(isinstance(value, ValueError) for value in outcomes), 1)
                result = await client.get_task(GetTaskRequest(id=task.id))
                expected = "小林已接受" if result.status.state == TaskState.TASK_STATE_COMPLETED else "小林已拒绝"
                self.assertIn(expected, outcomes)
