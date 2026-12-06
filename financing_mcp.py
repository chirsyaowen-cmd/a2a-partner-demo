"""Codex 的融资演示 MCP，通过 HTTP 从工作台读取模拟数据。"""
import os
import re
from typing import Annotated, Any

import httpx
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field


mcp = FastMCP("融资撮合演示", instructions="三个工具读取本地工作台的模拟数据。msg-001 是已预置的林玥会话。")
Q17 = re.compile(r"(?<![A-Za-z0-9_])Q17(?![A-Za-z0-9_])")


class Criteria(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stages: str = ""
    sectors: str = ""
    support: str = ""


async def web_request(method: str, path: str, **kwargs) -> dict[str, Any]:
    base = os.getenv("FINANCING_DEMO_URL", "http://127.0.0.1:8770/mcp-demo").rstrip("/")
    password = os.getenv("PARTNER_OWNER_PASSWORD")
    try:
        async with httpx.AsyncClient(timeout=5, auth=("owner", password) if password else None) as client:
            response = await client.request(method, base + path, headers={"X-Workspace-Action": "1"}, **kwargs)
    except httpx.RequestError as exc:
        raise ValueError("无法连接模拟 Web 服务，请检查工作台和 FINANCING_DEMO_URL。") from exc
    if response.is_error:
        detail = response.json().get("error") if "application/json" in response.headers.get("content-type", "") else None
        raise ValueError(f"模拟 Web 接口返回 HTTP {response.status_code}。{detail or ''}")
    return response.json()


@mcp.tool()
async def get_project_criteria(
    project_id: str = "00000000-0000-4000-8000-000000000001",
    revision: Annotated[int, Field(ge=1)] = 1,
) -> dict[str, Any]:
    """按项目 ID 和已确认介绍的版本读取筛选条件。默认值对应当前模拟项目。"""
    return await web_request("POST", "/workspace/investor-criteria", json={"project_id": project_id, "revision": revision})


@mcp.tool()
async def find_investors(criteria: Criteria) -> dict[str, Any]:
    """用 stages（融资阶段）、sectors（行业）、support（希望获得的帮助）筛选模拟投资人。至少填写一项。"""
    return await web_request("POST", "/workspace/find-investors", json={"criteria": criteria.model_dump(exclude_unset=True)})


@mcp.tool()
async def get_investor_reply(message_id: str = "msg-001", cursor: Annotated[int, Field(ge=0)] = 0) -> dict[str, Any]:
    """读取一页新增消息，只返回正文带独立 Q17 标记的 assistant 回复。正文在 content 数组里。
    对同一 message_id，续读时传 data.next_cursor。data.has_more 为真时继续读取，即使本页没有匹配。
    """
    result = await web_request("GET", "/localassistant/message", params={"message_id": message_id, "cursor": cursor})
    data = result["data"]
    replies = [
        message for message in data["messages"]
        if message["role"] == "assistant" and any(
            part.get("type") == "text" and Q17.search(part["text"]) for part in message["content"]
        )
    ]
    return {"data": {**data, "messages": replies}}


if __name__ == "__main__":
    mcp.run(transport="stdio")
