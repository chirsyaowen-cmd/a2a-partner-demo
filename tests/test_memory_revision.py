import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

import memory_demo


class MemoryRevisionTest(unittest.TestCase):
    def test_revised_partner_preferences_survive_restart_and_search(self):
        first = "只找杭州的技术合伙人"
        revision = "城市不限，但要懂硬件"

        with tempfile.TemporaryDirectory() as data:
            cli = [sys.executable, memory_demo.__file__, "--data", data]

            def restart(*args):
                result = subprocess.run(
                    [*cli, *args], text=True, capture_output=True, timeout=180,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout.strip()

            def remember(text, extracted):
                if os.getenv("RUN_LIVE_DEEPSEEK") == "1":
                    restart("remember", text, "--yes")
                    return
                # 默认固定云端提取结果，本地保存、更新和向量检索都走真实实现。
                with (
                    patch.object(memory_demo, "extract", return_value=extracted),
                    patch.dict(os.environ, {"DEEPSEEK_API_KEY": "fixture"}),
                    patch.object(sys, "argv", cli[1:] + ["remember", text, "--yes"]),
                    redirect_stdout(StringIO()),
                ):
                    self.assertEqual(memory_demo.main(), 0)

            remember(first, {"city": "杭州", "role": "技术合伙人"})
            self.assertEqual(restart("show"), "城市：杭州；角色：技术合伙人")

            remember(revision, {"city": "不限", "skills": "硬件"})
            self.assertRegex(restart("show"), r"^城市：不限；角色：技术合伙人；技能：(懂)?硬件$")
            hits = restart("search", "对方需要会什么？").splitlines()
            self.assertTrue(hits, "应能找回技能记忆")
            self.assertRegex(hits[0], r"^找合伙人的技能要求：(懂)?硬件$")
            self.assertNotIn("杭州", "\n".join(hits))
