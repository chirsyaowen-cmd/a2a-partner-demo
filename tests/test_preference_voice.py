import asyncio
import base64
from contextlib import asynccontextmanager
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import discovery_store
import preference_voice
from partner_web import Instance, workspace


class VoiceCredentialsTest(unittest.TestCase):
    def test_trial_application_owns_all_connections(self):
        config = {"DOUBAO_VOICE_API_KEY": "another-project"}
        with patch.dict("os.environ", clear=True), patch("preference_voice.dotenv_values", return_value=config):
            self.assertEqual(preference_voice.auth_headers(), {"X-Api-Key": "another-project"})
            config["DOUBAO_VOICE_APP_ID"] = "123"
            self.assertFalse(preference_voice.auth_headers())
            config["DOUBAO_VOICE_ACCESS_TOKEN"] = "trial-token"
            headers = preference_voice.auth_headers()
            self.assertEqual(headers["X-Api-App-Id"], "123")
            self.assertEqual(headers["X-Api-Access-Key"], "trial-token")
            self.assertNotIn("X-Api-Key", headers)


class PreferenceVoiceTest(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        config = Instance("测试工作台", "", "https://owner.example", "", self.data, password="pw")
        self.client = self.enterContext(TestClient(workspace(config, 8765), base_url=config.public_url))
        self.auth = {"Authorization": "Basic " + base64.b64encode(b"owner:pw").decode(),
                     "Origin": config.public_url, "X-Workspace-Action": "1"}
        self.path = "/workspace/preference-voice"
        self.enterContext(patch("preference_voice.auth_headers", return_value=None))

    def test_access_and_offline_mode(self):
        for path in ("/preferences", "/workspace/preference-context"):
            self.assertEqual(self.client.get(path).status_code, 401)
        for headers in ({"Origin": self.auth["Origin"]}, {**self.auth, "Origin": "https://other.example"}):
            with self.subTest(headers=list(headers)), self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect(self.path, headers=headers):
                    pass
        with self.client.websocket_connect(self.path, headers=self.auth) as ws:
            self.assertEqual(ws.receive_json()["type"], "error")
        self.assertFalse(self.client.get("/workspace/preference-context", headers=self.auth).json()["live"])

    def test_investor_and_founder_save_targets(self):
        def context():
            return self.client.get("/workspace/preference-context", headers=self.auth).json()

        def post(op, **payload):
            return self.client.post("/workspace/" + op, headers=self.auth, json=payload)

        self.assertIsNone(context()["scope"])
        post("role", participant_role="investor")
        post("confirm-investor-preference", preference="只看种子轮", previous=None, screening_enabled=True)
        self.assertEqual(context()["preference"], "只看种子轮")
        self.assertTrue(context()["screening_enabled"])
        post("role", participant_role="founder")
        self.assertIsNone(context()["scope"])
        key = str(uuid4())
        with discovery_store.database(self.data) as db:
            db.execute("""INSERT INTO projects(project_id,version,filename,pages,passages,active)
                          VALUES(?,'1','样本.pdf',1,'[]',1)""", (key,))
        target = context()
        self.assertIn("样本.pdf", target["label"])
        parameters = dict(scope=target["scope"], previous_criteria=target["preference"])
        self.assertEqual(post("discovery-configure", criteria="能介绍工厂", **parameters).status_code, 200)
        self.assertEqual(post("discovery-configure", criteria="新的条件", **parameters).status_code, 400)
        self.assertEqual(context()["preference"], "能介绍工厂")
        with discovery_store.database(self.data) as db:
            setting, = discovery_store.settings(db, target["scope"])
            self.assertFalse(setting["enabled"] or setting["published"])

    def test_audio_in_and_out_and_disconnect(self):
        sent = []

        class Upstream:
            def __init__(self):
                self.events = asyncio.Queue()

            async def send(self, raw):
                event = json.loads(raw)
                sent.append(event)
                response = {"session.create": {"type": "session.created"},
                            "speech_text_buffer.commit": {"type": "response.output_audio.started"},
                            "input_audio_buffer.append": {"type": "response.output_audio.delta", "delta": "AAA="},
                            "response.cancel": {"type": "response.canceled"},
                            "session.close": {"type": "session.closed"}}[event["type"]]
                self.events.put_nowait(json.dumps(response))

            def __aiter__(self):
                return self

            async def __anext__(self):
                return await self.events.get()

        @asynccontextmanager
        async def connect(url, *, additional_headers, **_):
            self.assertEqual(url, preference_voice.URL)
            self.assertEqual(additional_headers, {"X-Api-Key": "test-only"})
            yield Upstream()

        with patch("preference_voice.auth_headers", return_value={"X-Api-Key": "test-only"}), patch("preference_voice.connect", connect):
            with self.client.websocket_connect(self.path, headers=self.auth) as ws:
                self.assertEqual(ws.receive_json()["type"], "session.created")
                self.assertEqual(ws.receive_json()["type"], "response.output_audio.started")
                audio = bytes(range(64)) * 10
                ws.send_bytes(audio)
                self.assertEqual(ws.receive_json(), {"type": "response.output_audio.delta", "delta": "AAA="})
                ws.send_text("response.cancel")
                self.assertEqual(ws.receive_json()["type"], "response.canceled")
                ws.close()
                self.assertEqual(ws.receive()["type"], "websocket.close")
        self.assertIn("投资偏好访谈助手", sent[0]["session"]["instructions"])
        self.assertEqual(sent[1]["text"], preference_voice.OPENING_QUESTION)
        self.assertEqual(base64.b64decode(sent[2]["audio"]), audio)
        self.assertEqual(sent[-1]["type"], "session.close")
