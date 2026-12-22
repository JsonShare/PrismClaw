"""业务域路由统一鉴权挂载的 HTTP 回归。

legal 测试夹具会覆盖 get_current_user 来切换用户；本文件不覆盖验签，
专门锁定生产 mount_domain_routers 的真实行为：无 token / 坏 token 必须
401，合法 JWT 经挂载依赖写入 request.state 后，域 router 依赖可读通。
"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from prismclaw.app import create_app
from prismclaw.app.auth.auth import create_jwt, mount_domain_routers
from subpackages.legal.api.case import router as case_router
from subpackages.legal.api.knowledge import router as knowledge_router

SECRET = "domain-mount-test-secret"
USER = "domain-mount-user"


def _client() -> TestClient:
    app = FastAPI()
    app.state.web_deps = SimpleNamespace(web_settings=SimpleNamespace(jwt_secret=SECRET))
    mount_domain_routers(
        app,
        [
            (knowledge_router, "/api"),
            (case_router, "/api"),
        ],
    )
    return TestClient(app)


def test_domain_routes_reject_missing_and_invalid_token() -> None:
    client = _client()

    assert client.get("/api/legal/kb/scopes").status_code == 401
    assert client.get("/api/legal/case").status_code == 401

    headers = {"Authorization": "Bearer not-a-jwt"}
    assert client.get("/api/legal/kb/scopes", headers=headers).status_code == 401
    assert client.get("/api/legal/case", headers=headers).status_code == 401


def test_domain_routes_accept_valid_jwt_and_inject_user_state() -> None:
    client = _client()
    headers = {"Authorization": f"Bearer {create_jwt(USER, SECRET)}"}

    scopes = client.get("/api/legal/kb/scopes", headers=headers)
    assert scopes.status_code == 200
    assert scopes.json()["scopes"]

    cases = client.get("/api/legal/case", headers=headers)
    assert cases.status_code == 200
    assert cases.json() == {"items": []}


def test_router_without_core_user_state_still_fails_closed() -> None:
    app = FastAPI()
    app.include_router(knowledge_router, prefix="/api")
    app.include_router(case_router, prefix="/api")
    client = TestClient(app)

    assert client.get("/api/legal/kb/scopes").status_code == 401
    assert client.get("/api/legal/case").status_code == 401


def test_cors_preflight_allows_case_patch() -> None:
    client = TestClient(create_app())

    response = client.options(
        "/api/legal/case/case-1",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "PATCH",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )

    assert response.status_code == 200
    allowed_methods = response.headers["access-control-allow-methods"].split(", ")
    assert "PATCH" in allowed_methods
    allowed_headers = response.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed_headers
    assert "content-type" in allowed_headers
