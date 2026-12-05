import unittest
from types import SimpleNamespace
from unittest.mock import patch

import public_search


class PublicSearchTest(unittest.TestCase):
    def search(self, calls):
        client = self.enterContext(patch("clarifications.model_client")).return_value.__enter__.return_value
        message = SimpleNamespace(content="模型写下的地址 https://unverified.example/",
                                  server_tool_calls=[{"calls": calls}])
        create = client.chat.completions.create
        create.return_value = SimpleNamespace(choices=[SimpleNamespace(message=message)])
        results = public_search.search_public_web("纸箱拆垛")
        self.assertEqual(create.call_args.kwargs["tools"], [{"type": "deepseek_web_search"}])
        return results

    def test_returns_unique_urls_from_search_service(self):
        source = {"title": "拆垛教程", "url": "https://docs.example/tutorial",
                  "snippet": "纸箱拆垛", "site_name": "产品文档", "published_at": None}
        call = {"type": "deepseek_web_search", "kind": "search", "status": "completed",
                "sources": [source, source]}
        self.assertEqual(self.search([call]), [source])
        self.assertEqual(self.search([dict(call, sources=[])]), [])

    def test_missing_or_failed_search_does_not_become_an_empty_result(self):
        with self.assertRaisesRegex(ValueError, "没有执行"):
            self.search([])
        with self.assertRaisesRegex(ValueError, "未成功"):
            self.search([{"type": "deepseek_web_search", "kind": "search", "status": "failed"}])
