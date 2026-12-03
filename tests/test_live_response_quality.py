"""Opt-in real-model regression using only fictional, annotated conversations."""
import json
import os
import tempfile
import unittest
from pathlib import Path

import knowledge
import response_quality
from scripts.eval_response_quality import grade


@unittest.skipUnless(os.getenv("RUN_LIVE_QUALITY") == "1", "设置 RUN_LIVE_QUALITY=1 运行真实模型质量回归")
class LiveQualityTest(unittest.TestCase):
    def test_annotated_conversations(self):
        cases = json.loads((Path(__file__).parent/"fixtures/response_quality.json").read_text())
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            knowledge.initialize(data)
            for case in cases:
                with self.subTest(case=case["id"]):
                    result = response_quality.inspect(data,"general",case["question"],case["reply"],daily_budget=200000)
                    self.assertEqual(grade(case,result),[],result)
