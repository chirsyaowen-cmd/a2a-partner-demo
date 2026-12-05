"""用投资人提供的公开关键词搜索网页，返回搜索服务列出的来源。"""
import argparse
import json

import clarifications as qa
import model_usage


def search_public_web(query, *, require_search=False):
    query = qa.clean(query)
    with qa.model_client(45) as client:
        response = model_usage.complete(
            client, model=qa.MODEL, tools=[{"type": "deepseek_web_search"}],
            messages=[
                {"role": "system", "content": "请根据用户的公开关键词调用文字网页搜索。"
                 "优先查找产品官网、技术文档和原始公告。检索完成后简短回复。"},
                {"role": "user", "content": query},
            ],
            extra_body={"thinking": {"type": "disabled"}}, max_tokens=700,
        )
    if not response.choices:
        raise ValueError("搜索服务未返回响应，请重试。")
    message = response.choices[0].message
    steps = getattr(message, "server_tool_calls", None) or []
    searches = [call for step in steps for call in step.get("calls", [])
                if call.get("type") == "deepseek_web_search"
                and call.get("kind") in ("search", "deep_search")]
    if not searches:
        if require_search:
            # 用户明确要检索时，直接执行一次搜索；不采用模型自行给出的链接。
            with qa.model_client(30) as client:
                page = client.post("/v1/tools/search", cast_to=object,
                                   body={"query": query[:128], "count": 8})
            results = page.get("results") if isinstance(page, dict) else None
            if not isinstance(results, list):
                raise ValueError("搜索接口没有返回可读取的网页列表，请重试。")
            searches = [{"status": "completed", "sources": [
                dict(item, published_at=item.get("date")) for item in results if isinstance(item, dict)]}]
        else:
            raise ValueError("模型没有执行网页搜索，请换一组关键词重试。")

    sources = {}
    for call in searches:
        if call.get("status") != "completed" or not isinstance(call.get("sources"), list):
            raise ValueError("网页搜索未成功返回来源，请重试。")
        for source in call["sources"]:
            url = source.get("url")
            if isinstance(url, str) and url.startswith(("https://", "http://")) and url not in sources:
                sources[url] = {"title": source.get("title") or url, "url": url,
                                "snippet": source.get("snippet") or "",
                                "site_name": source.get("site_name"), "published_at": source.get("published_at")}
    return list(sources.values())


def verify_excerpt(url, quote):
    """通过同一搜索服务读取原页，核对搜索摘录（忽略排版空白）。"""
    try:
        with qa.model_client(15) as client:
            page = client.post("/v1/tools/fetch", cast_to=object, body={"url": url})
    except qa.APIError:
        return False
    content = page.get("content") if isinstance(page, dict) else None
    return isinstance(content, str) and "".join(quote.split()) in "".join(content.split())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", help="公开的项目名、产品用途或竞品关键词")
    try:
        results = search_public_web(parser.parse_args().query)
    except qa.APIError as exc:
        status = getattr(exc, "status_code", None)
        parser.exit(1, f"请求搜索服务失败（HTTP {status}）。\n" if status else "无法连接搜索服务，请重试。\n")
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(results, ensure_ascii=False, indent=2))
