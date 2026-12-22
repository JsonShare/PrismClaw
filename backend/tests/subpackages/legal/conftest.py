"""案件看板后端测试夹具：TestClient、鉴权覆盖、导入流水线常用夹具。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from case_fixtures import CASE, USER
from fastapi import FastAPI
from fastapi.testclient import TestClient

from prismclaw.app.auth.auth import get_current_user, mount_domain_routers
from prismclaw.infra.workspace_paths import resolve_user_root
from subpackages.legal.api.case import router as case_router


@pytest.fixture()
def client() -> TestClient:
    """案件路由的最小挂载：复用生产 mount_domain_routers，再覆盖验签身份。"""
    app = FastAPI()
    mount_domain_routers(app, [(case_router, "/api")])
    app.dependency_overrides[get_current_user] = lambda: USER
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture()
def case_ws() -> Callable[[str], Path]:
    """建案件工作区目录（导入第 ① 步的核心动作），返回路径。"""

    def _make(case_id: str) -> Path:
        root = resolve_user_root(USER) / case_id
        root.mkdir(parents=True, exist_ok=True)
        return root

    return _make


@pytest.fixture()
def create_case(client: TestClient) -> Callable[..., dict[str, Any]]:
    """走 API 建案（导入第 ③ 步），返回 CaseDetail；失败直接断言给出响应体。"""

    def _create(case_id: str = CASE, **overrides: Any) -> dict[str, Any]:
        body: dict[str, Any] = {"id": case_id, "name": "合成演示案件服务合同纠纷"}
        body.update(overrides)
        resp = client.post("/api/legal/case", json=body)
        assert resp.status_code == 200, resp.text
        return resp.json()["case"]

    return _create
