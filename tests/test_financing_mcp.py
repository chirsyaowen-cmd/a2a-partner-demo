import asyncio
from contextlib import AsyncExitStack
from pathlib import Path
import sys
import unittest

import httpx
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from financing_demo_api import app


class FinancingMCPTest(unittest.IsolatedAsyncioTestCase):
    async def test_gmail_search_combines_filters_and_preserves_message_text(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            result = await client.get("/gmail/messages", params={"query": "林玥 试点", "sender": "LIN.YUE@"})
            mails = result.json()["messages"]
            self.assertEqual([m["id"] for m in mails], ["mail-003", "mail-001"])
            self.assertIn("12 月 9 日 14:00", mails[0]["body"])
            self.assertIn("漏检率和误报率", mails[1]["body"])
            result = await client.get("/gmail/messages", params={"query": "首次续约", "sender": "林玥"})
            self.assertEqual(result.json()["messages"], [])

    async def test_codex_tools_over_stdio_and_http(self):
        config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
        with config.bind_socket() as sock:
            server = uvicorn.Server(config)
            web = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        if web.done():
                            await web
                            self.fail("模拟 Web 服务未启动")
                        await asyncio.sleep(0.01)
                script = Path(__file__).resolve().parents[1] / "financing_mcp.py"
                params = StdioServerParameters(command=sys.executable, args=[str(script)],
                                              env={"FINANCING_DEMO_URL": f"http://127.0.0.1:{sock.getsockname()[1]}"})
                async with AsyncExitStack() as stack:
                    streams = await stack.enter_async_context(stdio_client(params))
                    client = await stack.enter_async_context(ClientSession(*streams))
                    await client.initialize()
                    self.assertEqual({t.name for t in (await client.list_tools()).tools},
                                     {"get_project_criteria", "find_investors", "get_investor_reply", "search_gmail_messages"})
                    inbox = (await client.call_tool("search_gmail_messages", {
                        "query": "漏检率", "sender": "林玥", "subject": "试点资料"
                    })).structuredContent
                    self.assertTrue(inbox["simulated"])
                    self.assertEqual([m["id"] for m in inbox["messages"]], ["mail-001"])
                    self.assertIn("12 月 7 日 18:00", inbox["messages"][0]["body"])
                    criteria = (await client.call_tool("get_project_criteria", {})).structuredContent
                    self.assertEqual(criteria, {"stages": "种子轮", "sectors": "工业 AI", "support": ""})
                    matches = (await client.call_tool("find_investors", {"criteria": criteria})).structuredContent["matches"]
                    self.assertEqual([p["id"] for p in matches], ["demo-lin-yue"])
                    self.assertTrue(matches[0]["reasons"] and matches[0]["preference"])
                    self.assertEqual(matches[0]["name"], "林玥")
                    first = (await client.call_tool("get_investor_reply", {"message_id": "msg-001"})).structuredContent["data"]
                    self.assertEqual([m["id"] for m in first["messages"]], ["turn-003"])
                    self.assertTrue(first["has_more"])
                    self.assertIn("Q17", first["messages"][0]["content"][1]["text"])
                    second = (await client.call_tool("get_investor_reply", {"cursor": first["next_cursor"]})).structuredContent["data"]
                    self.assertEqual([m["id"] for m in second["messages"]], ["turn-005"])
                    self.assertFalse(second["has_more"])
                    end = (await client.call_tool("get_investor_reply", {"cursor": second["next_cursor"]})).structuredContent["data"]
                    self.assertEqual(end, {"messages": [], "has_more": False, "next_cursor": second["next_cursor"]})
                    for tool, args in [
                        ("get_project_criteria", {"revision": 2}),
                        ("get_project_criteria", {"project_id": "unknown"}),
                        ("find_investors", {"criteria": {}}),
                        ("get_investor_reply", {"message_id": "unknown"}),
                        ("get_investor_reply", {"cursor": 999}),
                    ]:
                        with self.subTest(tool=tool, args=args):
                            self.assertTrue((await client.call_tool(tool, args)).isError)
            finally:
                server.should_exit = True
                await web
