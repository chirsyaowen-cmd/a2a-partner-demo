"""供融资 MCP 调用的只读模拟接口，挂在工作台的 /mcp-demo 下。"""
import json
from pathlib import Path

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

import investor_search


DEMO = json.loads((Path(__file__).parent / "examples/financing-mcp.json").read_text(encoding="utf-8"))


async def json_object(request):
    payload = await request.json()
    if not isinstance(payload, dict):
        raise ValueError("请求正文须为 JSON 对象。")
    return payload


async def project_criteria(request):
    payload = await json_object(request)
    project = DEMO["project"]
    if payload.get("project_id") != project["project_id"]:
        return JSONResponse({"error": "找不到该模拟项目的已确认介绍。"}, 404)
    revision = payload.get("revision")
    if type(revision) is not int or revision < 1:
        raise ValueError("revision 须为正整数。")
    if revision != project["revision"]:
        return JSONResponse({"error": "介绍版本已变化。", "revision": project["revision"]}, 409)
    return JSONResponse(project["criteria"])


async def find_investors(request):
    payload = await json_object(request)
    return JSONResponse({"matches": investor_search.search(payload.get("criteria"), endpoints={})})


async def messages(request):
    thread = DEMO["threads"].get(request.query_params.get("message_id"))
    if thread is None:
        return JSONResponse({"error": "找不到该模拟消息。"}, 404)
    raw_cursor = request.query_params.get("cursor", "0")
    if not raw_cursor.isascii() or not raw_cursor.isdigit():
        raise ValueError("cursor 须为上次返回的 next_cursor，首次读取传 0。")
    cursor = int(raw_cursor)
    if cursor > len(thread):
        raise ValueError("cursor 超出当前消息范围。")
    page = thread[cursor:cursor + 3]
    next_cursor = cursor + len(page)
    return JSONResponse({"data": {"messages": page, "next_cursor": next_cursor, "has_more": next_cursor < len(thread)}})


async def bad_input(request, exc):
    return JSONResponse({"error": str(exc)}, 400)


async def search_gmail_messages(request):
    params = request.query_params
    terms = params.get("query", "").casefold().split()
    sender = params.get("sender", "").strip().casefold()
    subject = params.get("subject", "").strip().casefold()
    matches = []
    for mail in DEMO["gmail_inbox"]:
        if sender not in mail["from"].casefold() or subject not in mail["subject"].casefold():
            continue
        text = "\n".join((mail["from"], mail["subject"], mail["body"])).casefold()
        if all(term in text for term in terms):
            matches.append(mail)
    matches.sort(key=lambda mail: mail["received_at"], reverse=True)
    return JSONResponse({"simulated": True, "messages": matches})


app = Starlette(routes=[
    Route("/workspace/investor-criteria", project_criteria, methods=["POST"]),
    Route("/workspace/find-investors", find_investors, methods=["POST"]),
    Route("/localassistant/message", messages),
    Route("/gmail/messages", search_gmail_messages),
], exception_handlers={ValueError: bad_input})
