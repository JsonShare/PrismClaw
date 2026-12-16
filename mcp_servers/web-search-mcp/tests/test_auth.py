from __future__ import annotations

import httpx
import pytest

from web_search_mcp.server.app import build_http_app, settings


@pytest.fixture
def _token_env(monkeypatch):
    monkeypatch.setattr(settings, "token", "secret")
    yield


async def test_health_is_exempt(_token_env) -> None:
    transport = httpx.ASGITransport(app=build_http_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


async def test_mcp_requires_token(_token_env) -> None:
    transport = httpx.ASGITransport(app=build_http_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        missing = await client.post("/mcp")
        wrong = await client.post("/mcp", headers={"Authorization": "nope"})
    assert missing.status_code == 401
    assert wrong.status_code == 401


async def test_empty_token_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(settings, "token", "")
    transport = httpx.ASGITransport(app=build_http_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/mcp")
    assert resp.status_code == 503


async def test_mcp_disables_dns_rebinding_protection(_token_env, monkeypatch) -> None:
    """容器内以服务名访问时必须不被 DNS rebinding 保护挡成 421。

    mcp 的 streamable_http_app 在 host=127.0.0.1 时默认开启 Host 白名单，
    compose 里 app 用 ``http://web-search-mcp:9002/mcp`` 请求，Host 是
    ``web-search-mcp:9002`` → 不在白名单 → 421 Misdirected Request，MCP
    连接直接 failed（实测日志可见）。

    421 在进入业务逻辑前就由 TransportSecurityMiddleware 返回，而
    ``middleware_stack`` 要等 app 启动后才构建，因此这里直接捕获传给
    ``streamable_http_app`` 的 transport_security 参数。
    """
    captured: dict = {}

    def _spy(**kwargs):
        captured.update(kwargs)
        raise RuntimeError("stop-after-capture")

    import web_search_mcp.server.app as app_mod

    monkeypatch.setattr(app_mod.mcp, "streamable_http_app", _spy)
    with pytest.raises(RuntimeError, match="stop-after-capture"):
        build_http_app()

    security = captured.get("transport_security")
    assert security is not None, "未显式传入 transport_security，会落到 mcp 的 Host 白名单默认值"
    assert not security.enable_dns_rebinding_protection, (
        "DNS rebinding 保护仍开启：compose 服务名 web-search-mcp:9002 "
        "不在 allowed_hosts 中，POST /mcp 会返回 421"
    )
