"""Opt-in real-model regression using only fictional, annotated conversations."""
import json
import os
import tempfile
import unittest
import subprocess
import sys
from pathlib import Path

import knowledge
import response_quality
from scripts.eval_response_quality import grade


@unittest.skipUnless(os.getenv("RUN_LIVE_QUALITY") == "1", "设置 RUN_LIVE_QUALITY=1 运行真实模型质量回归")
class LiveQualityTest(unittest.TestCase):
    def test_multiturn_owner_flow(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(__file__).resolve().parents[1]
            for name in ("quality_multiturn.json","quality_holdout.json"):
                with self.subTest(dataset=name):
                    output = Path(temporary)/name
                    result = subprocess.run([sys.executable,str(root/"scripts/eval_quality_multiturn.py"),
                        "--cases",str(root/"tests/fixtures"/name),"--output",str(output)],
                        capture_output=True,text=True,timeout=360)
                    self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_annotated_conversations(self):
        cases = json.loads((Path(__file__).parent/"fixtures/response_quality.json").read_text())
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            knowledge.initialize(data)
            for case in cases:
                with self.subTest(case=case["id"]):
                    result = response_quality.inspect(data,"general",case["question"],case["reply"],daily_budget=200000)
                    self.assertEqual(grade(case,result),[],result)
