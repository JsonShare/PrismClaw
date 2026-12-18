"""scheduled_tasks 路由 workspace_id 裸透传收口回归（G 终审断链修复 2）。

锁定的不变量：create 与 PATCH 的 workspace_id（body / query / header 任一来源）
一律过 ``_routes_helpers._clean_workspace_id``（单源在
``workspace_ids.clean_workspace_id``）：保留名及大小写变体、含 ``:`` 的非法
id 一律 400，不得裸透传进 ``build_web_session_key`` 的 ``web:{user}:{wid}``
约定污染会话键；合法 id（含 ``default``）原样存入、不被 casefold。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web.routers.scheduled_tasks import scheduler_router
from prismclaw.infra.settings import SchedulerSettings
from prismclaw.schema.scheduler import ScheduledTask

USER = "tester"

# 保留名 + 大小写变体 + 含 ":" 的非法 id（会污染 web:{user}:{wid} 会话键约定）
BAD_WORKSPACE_IDS = ("sessions", "Sessions", "web:evil:wid")

_VALID_SCHEDULE = {"type": "hour", "minute": 0}


class _FakeSchedulerStore:
    def __init__(self) -> None:
        self.tasks: dict[str, ScheduledTask] = {}

    async def count_user_tasks(self, user_id: str) -> int:
        _ = user_id
        return len(self.tasks)

    async def get_task(self, task_id: str) -> ScheduledTask | None:
        return self.tasks.get(task_id)

    async def put_task(self, task: ScheduledTask) -> None:
        self.tasks[task.id] = task


@pytest.fixture()
def store() -> _FakeSchedulerStore:
    return _FakeSchedulerStore()


@pytest.fixture()
def client(store: _FakeSchedulerStore) -> TestClient:
    app = FastAPI()
    app.include_router(scheduler_router)
    app.dependency_overrides[get_current_user] = lambda: USER
    app.state.web_deps = SimpleNamespace(
        scheduler_store=store,
        settings_full=SimpleNamespace(scheduler=SchedulerSettings()),
        scheduler_engine=None,
        redis_client=None,
    )
    return TestClient(app, raise_server_exceptions=False)


def _create_body(wid: str | None) -> dict[str, object]:
    return {
        "name": "巡检",
        "instruction": "检查工作区",
        "schedule": _VALID_SCHEDULE,
        "workspace_id": wid,
    }


def _seed_task(store: _FakeSchedulerStore) -> ScheduledTask:
    task = ScheduledTask(
        user_id=USER,
        workspace_id="default",
        name="t",
        instruction="i",
        cron_expr="0 * * * *",
        schedule_spec=_VALID_SCHEDULE,
    )
    store.tasks[task.id] = task
    return task


# ── create：body / query 来源同样收口 ─────────────────────────────────


@pytest.mark.parametrize("wid", BAD_WORKSPACE_IDS)
def test_create_rejects_bad_workspace_id(
    client: TestClient, store: _FakeSchedulerStore, wid: str
) -> None:
    resp = client.post("/api/scheduled-tasks", json=_create_body(wid))
    assert resp.status_code == 400
    assert store.tasks == {}


@pytest.mark.parametrize("wid", BAD_WORKSPACE_IDS)
def test_create_query_param_workspace_id_also_guarded(
    client: TestClient, store: _FakeSchedulerStore, wid: str
) -> None:
    resp = client.post(f"/api/scheduled-tasks?workspace_id={wid}", json=_create_body(None))
    assert resp.status_code == 400
    assert store.tasks == {}


def test_create_accepts_default_and_custom_ids(
    client: TestClient, store: _FakeSchedulerStore
) -> None:
    assert client.post("/api/scheduled-tasks", json=_create_body("default")).status_code == 201
    assert client.post("/api/scheduled-tasks", json=_create_body("MyWs")).status_code == 201
    assert {t.workspace_id for t in store.tasks.values()} == {"default", "MyWs"}


# ── PATCH：显式传 workspace_id 同样收口 ───────────────────────────────


@pytest.mark.parametrize("wid", BAD_WORKSPACE_IDS)
def test_patch_rejects_bad_workspace_id(
    client: TestClient, store: _FakeSchedulerStore, wid: str
) -> None:
    task = _seed_task(store)

    resp = client.patch(f"/api/scheduled-tasks/{task.id}", json={"workspace_id": wid})

    assert resp.status_code == 400
    # 拒绝发生在写入之前：既有任务不被污染
    assert store.tasks[task.id].workspace_id == "default"


def test_patch_accepts_default_and_custom_ids(
    client: TestClient, store: _FakeSchedulerStore
) -> None:
    task = _seed_task(store)

    resp = client.patch(f"/api/scheduled-tasks/{task.id}", json={"workspace_id": "MyWs"})

    assert resp.status_code == 200
    assert store.tasks[task.id].workspace_id == "MyWs"
