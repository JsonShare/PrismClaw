from __future__ import annotations

import json
from contextlib import asynccontextmanager

import httpx
import pytest

from lightrag_mcp.config import DEFAULT_ENABLED_TOOLS
from lightrag_mcp.infra.runtime import close_state, init_state
from lightrag_mcp.server.app import build_http_app, settings


@pytest.fixture
def _token(monkeypatch):
    monkeypatch.setattr(settings, "token", "secret")
    init_state(settings)


@asynccontextmanager
async def _live_app():
    """ASGITransport 不触发 Starlette lifespan，需手动进入以启动 MCP session manager。"""
    app = build_http_app()
    async with app.router.lifespan_context(app):
        try:
            yield app
        finally:
            await close_state()


def _rpc(method: str, params: dict | None = None, rid: int = 1) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})


async def _post(client, payload: str, headers: dict) -> httpx.Response:
    return await client.post(
        "/mcp",
        content=payload,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **headers,
        },
    )


def _sse_json(response: httpx.Response) -> dict:
    """stateful streamable-http 默认返回 SSE：取 data: 行的 JSON。"""
    text = response.text
    if text.lstrip().startswith("{"):
        return response.json()
    for line in text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    raise AssertionError(f"响应既非 JSON 也无 SSE data 行：{text[:300]}")


async def _initialize(client, auth: dict) -> dict:
    """stateful streamable-http：initialize 响应带 mcp-session-id，后续请求必须携带。"""
    resp = await _post(
        client,
        _rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        ),
        auth,
    )
    assert resp.status_code == 200, resp.text
    session_id = resp.headers.get("mcp-session-id")
    assert session_id, "initialize 未返回 mcp-session-id"
    return {"Mcp-Session-Id": session_id}


async def test_tools_list_exposes_only_whitelist(_token):
    """核心契约：tools/list 恰好 10 个查询工具，写工具不可见。"""
    auth = {"Authorization": "secret"}
    async with _live_app() as app:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            session = await _initialize(client, auth)
            list_resp = await _post(client, _rpc("tools/list", {}), {**auth, **session})

    assert list_resp.status_code == 200, list_resp.text
    body = _sse_json(list_resp)
    tools = body.get("result", {}).get("tools", [])
    names = {t["name"] for t in tools}
    assert names == set(DEFAULT_ENABLED_TOOLS.split(",")), f"实际工具集：{names}"
    assert "insert_text" not in names
    assert "delete_document" not in names
    assert "get_health" in names


async def test_direct_call_write_tool_returns_not_found(_token):
    """即使绕过 tools/list 直接 call 写工具，也必须 not found（fail-closed）。"""
    auth = {"Authorization": "secret"}
    async with _live_app() as app:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            session = await _initialize(client, auth)
            resp = await _post(
                client,
                _rpc("tools/call", {"name": "insert_text", "arguments": {"text": "x"}}),
                {**auth, **session},
            )

    assert resp.status_code == 200, resp.text
    body = _sse_json(resp)
    # mcp 2.3.0 未注册工具返回 result.isError=true + "Unknown tool:" 文本
    result = body.get("result", {})
    is_error = result.get("isError") is True or "error" in body
    assert is_error, f"直接 call 写工具应返回错误：{body}"
    text = json.dumps(result, ensure_ascii=False)
    assert "Unknown tool" in text or "not found" in text.lower(), body
