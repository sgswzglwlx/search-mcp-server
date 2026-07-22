"""
MCP Search Server — 给 AI 用的搜索引擎 MCP 服务
支持 SSE 传输模式，部署到 Render 免费实例，无需任何 API Key
"""

from mcp.server import Server
from mcp.types import Tool, TextContent
from mcp.server.sse import SseServerTransport
from starlette.applications import Starlette
from starlette.routing import Mount, Route
import asyncio, json, os, re
from typing import Any
from urllib.parse import parse_qs, urlparse

# ─── 搜索引擎 ───────────────────────────────────────────

try:
    from duckduckgo_search import DDGS
    HAS_DDG = True
except ImportError:
    HAS_DDG = False

import httpx

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


async def search_ddg(query: str, max_results: int = 10) -> list[dict]:
    """DuckDuckGo 搜索"""
    def _run():
        with DDGS() as ddgs:
            return [
                {"title": r.get("title",""), "url": r.get("href",""),
                 "snippet": r.get("body","")}
                for r in ddgs.text(query, max_results=max_results)
            ]
    try:
        return await asyncio.to_thread(_run)
    except Exception:
        return []


async def search_bing(query: str, max_results: int = 10) -> list[dict]:
    """Bing 搜索（解析 HTML）"""
    url = f"https://www.bing.com/search?q={query}&count={max_results}"
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=15.0,
                                     verify=False) as c:
            r = await c.get(url, headers=HEADERS)
            r.raise_for_status()
            results = []
            for m in re.finditer(r'<li[^>]*class="b_algo"[^>]*>(.*?)</li>',
                                 r.text, re.DOTALL):
                block = m.group(1)
                tm = re.search(r'<h2><a[^>]*href="([^"]*)"[^>]*>(.*?)</a>',
                               block, re.DOTALL)
                sm = re.search(r'<p[^>]*>(.*?)</p>', block, re.DOTALL)
                if tm:
                    results.append({
                        "title": re.sub(r'<[^>]+>', '', tm.group(2)).strip(),
                        "url": tm.group(1),
                        "snippet": re.sub(r'<[^>]+>', '', sm.group(1)).strip()
                        if sm else "",
                    })
                if len(results) >= max_results:
                    break
            return results
    except Exception:
        return []


async def search_google(query: str, max_results: int = 10) -> list[dict]:
    """Google 搜索（解析 HTML）"""
    url = f"https://www.google.com/search?q={query}&num={max_results}"
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=15.0,
                                     verify=False) as c:
            r = await c.get(url, headers=HEADERS)
            r.raise_for_status()
            results = []
            for m in re.finditer(
                r'<div[^>]*class="[^"]*g[^"]*"[^>]*>(.*?)</div>\s*</div>',
                r.text, re.DOTALL
            ):
                block = m.group(1)
                tm = re.search(r'<h3[^>]*>(.*?)</h3>', block, re.DOTALL)
                lm = re.search(r'<a[^>]*href="(/url\?q=[^"&]+)', block)
                sm = re.search(r'<div[^>]*class="[^"]*VwiC3b[^"]*"[^>]*>'
                               r'(.*?)</div>', block, re.DOTALL)
                if tm:
                    title = re.sub(r'<[^>]+>', '', tm.group(1)).strip()
                    url_raw = lm.group(1) if lm else ""
                    if url_raw.startswith("/url?q="):
                        url_clean = parse_qs(urlparse(url_raw).query).get("q", [""])[0]
                    else:
                        url_clean = url_raw
                    snippet = re.sub(r'<[^>]+>', '', sm.group(1)).strip() if sm else ""
                    results.append({"title": title, "url": url_clean, "snippet": snippet})
                if len(results) >= max_results:
                    break
            return results
    except Exception:
        return []


async def search(query: str, max_results: int = 10) -> list[dict]:
    """三级降级搜索：DuckDuckGo → Bing → Google"""
    engines = []
    if HAS_DDG:
        engines.append(search_ddg(query, max_results))
    engines.append(search_bing(query, max_results))
    engines.append(search_google(query, max_results))

    for fn in engines:
        try:
            r = await fn
            if r:
                return r
        except Exception:
            continue
    return []


# ─── MCP 服务器 ──────────────────────────────────────────

app = Server("search-mcp")


@app.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="web_search",
            description="搜索互联网。支持中文和英文，返回标题、链接和摘要。",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {"type": "string",
                              "description": "搜索关键词"},
                    "max_results": {"type": "integer", "default": 10,
                                    "description": "返回数量(1-20)"},
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="search_news",
            description="搜索最新新闻。适合查时事、科技动态等。",
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {"type": "string",
                              "description": "新闻关键词"},
                    "max_results": {"type": "integer", "default": 10},
                },
                "required": ["query"],
            },
        ),
    ]


@app.call_tool()
async def call_tool(name: str, args: dict[str, Any] | None) -> list[TextContent]:
    args = args or {}
    query = args.get("query", "").strip()
    n = min(int(args.get("max_results", 10)), 20)

    if not query:
        return [TextContent(type="text", text="请输入搜索关键词")]

    if name == "web_search":
        results = await search(query, n)
    elif name == "search_news":
        results = await search(f"{query} news", n)
    else:
        return [TextContent(type="text", text=f"未知工具: {name}")]

    if not results:
        return [TextContent(type="text", text="没有找到结果")]

    lines = [f"🔍 {query}", "─" * 40]
    for i, r in enumerate(results, 1):
        lines.append(f"\n{i}. {r.get('title','')}")
        lines.append(f"   🔗 {r.get('url','')}")
        s = r.get('snippet', '').strip()
        if s:
            lines.append(f"   📝 {s[:200]}")
    return [TextContent(type="text", text="\n".join(lines))]


# ─── 启动 ──────────────────────────────────────────────

def main():
    port = int(os.environ.get("PORT", 8000))
    host = os.environ.get("HOST", "0.0.0.0")

    sse = SseServerTransport("/messages/")

    async def handle_sse(request):
        async with sse.connect_sse(
            request.scope, request.receive, request._send,
        ) as streams:
            await app.run(streams[0], streams[1],
                          app.create_initialization_options())

    starlette_app = Starlette(routes=[
        Route("/sse", endpoint=handle_sse),
        Mount("/messages/", app=sse.handle_post_message),
    ])

    import uvicorn
    print(f"🚀 Search MCP Server")
    print(f"   SSE: http://{host}:{port}/sse")
    print(f"   引擎: {'DuckDuckGo' if HAS_DDG else 'Bing/Google'}")
    uvicorn.run(starlette_app, host=host, port=port)


if __name__ == "__main__":
    main()
