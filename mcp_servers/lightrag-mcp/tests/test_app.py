from __future__ import annotations

import httpx
import pytest

from lightrag_mcp.server.app import build_http_app, settings


@pytest.fixture
def _token(monkeypatch):
    monkeypatch.setattr(settings, "token", "secret")


async def test_liveness_is_exempt_and_ok(_token) -> None:
    transport = httpx.ASGITransport(app=build_http_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["service"] == "lightrag-mcp"


async def test_mcp_requires_token(_token) -> None:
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


async def test_readiness_is_exempt_from_token(_token, monkeypatch) -> None:
    """readiness 免鉴权；用 stub 替换 probe，验证 200/503 映射。"""
    import lightrag_mcp.server.app as app_mod
    from lightrag_mcp.infra.runtime import close_state, init_state

    init_state(settings)  # ASGI 直连不跑 lifespan，手动初始化共享 client

    async def fake_probe(_client, _settings):
        class V:
            ready = False
            detail = "query LLM queue not ready"
            checks = {"query_queue_ready": 0}

        return V()

    monkeypatch.setattr(app_mod, "probe", fake_probe)
    transport = httpx.ASGITransport(app=build_http_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/ready")
    await close_state()  # 释放手动初始化的共享 client，避免资源泄漏
    assert resp.status_code == 503
    assert resp.json()["checks"]["query_queue_ready"] == 0
    assert "openai" not in resp.text.lower()


async def test_dns_rebinding_protection_explicitly_off(_token, monkeypatch) -> None:
    captured: dict = {}

    def _spy(**kwargs):
        captured.update(kwargs)
        raise RuntimeError("stop-after-capture")

    import lightrag_mcp.server.app as app_mod

    monkeypatch.setattr(app_mod.mcp, "streamable_http_app", _spy)
    with pytest.raises(RuntimeError, match="stop-after-capture"):
        build_http_app()
    security = captured.get("transport_security")
    assert security is not None
    assert security.enable_dns_rebinding_protection is False
