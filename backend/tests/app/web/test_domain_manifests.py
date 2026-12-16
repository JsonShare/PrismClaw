"""GET /api/domains/manifests：一个域坏掉不许连累其他域，但失败必须可查。

域 manifest 是 Node 生成、被 `.gitignore` 排除的构建产物（部署链里由
`npm run build` 内的 `gen:domains` 产出）。它缺失或被写坏时 `get_manifest()`
抛错，而这条路由原先只 `logger.exception` 一条日志就跳过该域——前端看到的是
「菜单里凭空少一项」，没有任何可查的地方。失败现在同时写进
`DomainRegistry.errors`，出口是 `GET /api/domains/status`。
"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from prismclaw.app.web.routers.domains import router as domains_router
from prismclaw.engine.foundation.domain_registry import DomainRegistry


def _good_bundle(name: str) -> SimpleNamespace:
    manifest = SimpleNamespace(
        key=name,
        label=f"{name} 域",
        icon="scale",
        path=f"/{name}",
        menus=[SimpleNamespace(key="draft", label="起草", icon="edit", parent="", group="")],
        pages=[SimpleNamespace(key="draft", path=f"/{name}/draft", js_asset="", css_asset="")],
    )
    return SimpleNamespace(name=name, get_manifest=lambda: manifest)


def _broken_bundle(name: str, error: Exception) -> SimpleNamespace:
    def _raise() -> SimpleNamespace:
        raise error

    return SimpleNamespace(name=name, get_manifest=_raise)


def _client(bundles: list[SimpleNamespace], registry: DomainRegistry | None) -> TestClient:
    app = FastAPI()
    app.include_router(domains_router)
    app.state.domain_bundles = bundles
    if registry is not None:
        app.state.domain_registry = registry
    return TestClient(app)


def test_broken_domain_is_skipped_without_breaking_the_others() -> None:
    """坏掉的域从响应里消失，好的域照常返回——隔离是刻意的。"""
    registry = DomainRegistry()
    client = _client(
        [_good_bundle("legal"), _broken_bundle("medical", ImportError("no _manifest_generated"))],
        registry,
    )

    response = client.get("/domains/manifests")

    assert response.status_code == 200
    assert [item["key"] for item in response.json()] == ["legal"]


def test_broken_domain_is_recorded_in_registry_errors() -> None:
    """跳过不等于吞掉：错误必须落到 registry，否则线上只能靠翻日志。"""
    registry = DomainRegistry()
    client = _client([_broken_bundle("medical", ImportError("no _manifest_generated"))], registry)

    client.get("/domains/manifests")

    assert "manifest:" in registry.errors["medical"]
    assert "no _manifest_generated" in registry.errors["medical"]


def test_status_exposes_the_manifest_failure() -> None:
    """闭环：失败之后，/domains/status 能直接查到是哪个域、坏在哪。"""
    registry = DomainRegistry()
    client = _client([_broken_bundle("medical", ImportError("no _manifest_generated"))], registry)

    client.get("/domains/manifests")
    status = client.get("/domains/status")

    assert status.status_code == 200
    assert "manifest:" in status.json()["medical"]


def test_missing_registry_does_not_break_the_endpoint() -> None:
    """装配里没挂 domain_registry 时（如精简部署）不能因此 500。"""
    client = _client([_broken_bundle("medical", RuntimeError("boom"))], None)

    response = client.get("/domains/manifests")

    assert response.status_code == 200
    assert response.json() == []
