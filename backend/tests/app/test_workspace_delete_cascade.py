"""G3 删除工作区级联清理会话 + G1 复核 MINOR 顺手修的接口层测试。

锁定的不变量：

  1. 删除工作区级联清理该工作区（``web:{user}:{wid}``）的全部 Redis 会话，
     其他工作区的会话不受影响；
  2. **分页回归（锁 bug）**：250 条会话一条不漏（``deleted_sessions == 250``）——
     递增 offset 边翻页边删会使 ZSET 缩短、offset 前移跳条（删前 200 漏 50），
     正确模式是每轮 ``offset=0`` 取第一页、收集后整批删、终止于空列表；
  3. 死条目（header 已缺失的悬空 id）混入历史：被过滤会让页变短，活会话仍须
     清完且终止于空列表、不卡死（终止条件是空列表，不是"不足一页"）；死墙
     （连续 ≥ 页大小死条目排活会话前）首页全死得大窗口复查，活会话不残留；
  4. store 异常（枚举整体失败 / 单条删除失败）或 store 缺失
     （``session_store=None``）→ 工作区目录仍删、返回 200、
     ``failed_sessions > 0``，且删除失败的残留 sid 不让清理循环空转；
     ``delete_session`` 返 ``False``（header 已被并发清理）幂等无害，
     不计 deleted 也不计 failed；
  5. 在途 run → 409 ``workspace has running sessions``，目录与会话均不删；
     其他工作区的 run 不误伤；
  6. G1 顺手修：create 非法 tier → 400 且不留孤儿目录（留目录会被"已存在
     409"永久封死）；PATCH/DELETE 保留 id（sessions 等系统目录）→ 400。
  7. rmtree 双重失败语义（复验 MINOR）：rmtree（含复活复查）全部失败 →
     200 + ``ok:false`` 且 **meta 保留**（展示名不丢、目录可见可重试）；
     rmtree 成功（复查目录不存在）才清 meta。

测试用 ``FakeRedisSessionStore``（子类化真实 ``RedisSessionStore``，fake client
精确复刻 ``zrevrangebyscore`` 的 LIMIT 分页语义）注入 WebDeps；禁用
``InMemorySessionStore``（其 ``list_session_history`` 恒返回 []，测了等于没测）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.engine.session_store import FakeRedisSessionStore

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web.chat.chat_protocol import SessionQueue
from prismclaw.app.web.routers import workspace as ws_router
from prismclaw.app.web.routers.workspace import workspace_router
from prismclaw.schema.session.ids import build_web_session_key

USER = "alice"


class _StubPresence:
    """``RunPresence`` 同构桩（只实现删除路径用到的两个方法）。"""

    def __init__(self, active: set[str]) -> None:
        self._active = active

    async def list_active(self, prefix: str) -> list[str]:
        return sorted(cid for cid in self._active if cid.startswith(prefix))

    async def read(self, conversation_id: str) -> str:
        return "active" if conversation_id in self._active else "idle"


class _ExplodingStore(FakeRedisSessionStore):
    """枚举即炸的 store：模拟 Redis 整体不可用。"""

    async def list_session_history(
        self, session_key: str, limit: int = 20, offset: int = 0
    ) -> list:
        raise RuntimeError("redis down")


class _FlakyStore(FakeRedisSessionStore):
    """单条 ``delete_session`` 抛异常的 store，其余行为与真实 store 一致。"""

    fail_sid: str = ""

    async def delete_session(self, session_id: str) -> bool:
        if session_id == self.fail_sid:
            raise RuntimeError("boom")
        return await super().delete_session(session_id)


class _FalseReturnStore(FakeRedisSessionStore):
    """单条 ``delete_session`` 返 ``False`` 的 store（header 已被并发清理的竞态形态）。"""

    skip_sid: str = ""

    async def delete_session(self, session_id: str) -> bool:
        if session_id == self.skip_sid:
            return False
        return await super().delete_session(session_id)


@pytest.fixture()
def user_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(ws_router, "resolve_user_root", lambda uid: tmp_path / f"web_{uid}")
    root = tmp_path / f"web_{USER}"
    root.mkdir(parents=True)
    return root


@pytest.fixture()
def store() -> FakeRedisSessionStore:
    return FakeRedisSessionStore()


@pytest.fixture()
def env(
    user_root: Path,
    store: FakeRedisSessionStore,
) -> tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace]:
    """可注入 store/queue/presence 的 TestClient 基建（WebDeps 同构装配）。"""
    queue = SessionQueue()
    deps = SimpleNamespace(
        session_store=store,
        session_queue=queue,
        run_presence=None,
        cleanup_working_dir_fn=None,
    )
    app = FastAPI()
    app.include_router(workspace_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: USER
    app.state.web_deps = deps
    client = TestClient(app, raise_server_exceptions=False)
    return client, store, queue, deps


def _api(wid: str) -> str:
    return f"/api/workspaces/{wid}"


def _key(wid: str) -> str:
    return build_web_session_key(USER, wid)


async def _seed(store: FakeRedisSessionStore, wid: str, n: int) -> list[str]:
    """在该工作区的历史索引下建 n 个会话，返回其 session id。"""
    key = _key(wid)
    ids: list[str] = []
    for i in range(n):
        tree = await store.create_new_session(key, wid, "default", title=f"会话{i}")
        # message_count=0 会触发 list_session_history 的后台计数回填任务，
        # 测试里置 1 保持确定性。
        tree.header.message_count = 1
        await store.save_header(tree)
        ids.append(tree.header.id)
    return ids


async def _plant_dead(store: FakeRedisSessionStore, wid: str, n: int) -> list[str]:
    """写 n 个 header 已缺失的悬空 id 进历史索引（TTL 过期后的死条目形态）。

    分数刻意高于活会话：逼出"第一页被死条目挤短、活会话还在后面"的场景。
    """
    key = _key(wid)
    ids: list[str] = []
    for i in range(n):
        sid = f"{key}:s:dead{i:04d}"
        await store._client.zadd(store._skey_history_key(key), {sid: 9.0e15})
        ids.append(sid)
    return ids


def _create(client: TestClient, wid: str, name: str | None = None) -> None:
    resp = client.post("/api/workspaces", json={"id": wid, "name": name or wid})
    assert resp.status_code == 200


# ── 1. 级联清理：只删目标工作区的会话 ─────────────────────────────────


def test_delete_workspace_cascades_only_its_sessions(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
    user_root: Path,
) -> None:
    client, store, _queue, _deps = env
    a_ids = asyncio.run(_seed(store, "wsA", 2))
    b_ids = asyncio.run(_seed(store, "wsB", 1))
    _create(client, "wsA")
    _create(client, "wsB")

    resp = client.delete(_api("wsA"))

    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "deleted_sessions": 2, "failed_sessions": 0}
    # A 的会话全部查不到、历史为空
    for sid in a_ids:
        assert asyncio.run(store.load(sid)) is None
    assert asyncio.run(store.list_session_history(_key("wsA"))) == []
    # B 不受任何影响
    for sid in b_ids:
        assert asyncio.run(store.load(sid)) is not None
    assert len(asyncio.run(store.list_session_history(_key("wsB")))) == 1
    # 目录与 meta 条目一并删除
    assert not (user_root / "wsA").exists()
    assert "wsA" not in ws_router.load_workspace_meta(user_root)
    assert (user_root / "wsB").is_dir()


# ── 2. 分页回归（锁 bug）──────────────────────────────────────────────


def test_delete_250_sessions_pagination_regression(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
) -> None:
    """250 条一条不漏：递增 offset 边翻页边删只删前 200、漏 50。"""
    client, store, _queue, _deps = env
    ids = asyncio.run(_seed(store, "wsBig", 250))
    _create(client, "wsBig")

    resp = client.delete(_api("wsBig"))

    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted_sessions"] == 250
    assert body["failed_sessions"] == 0
    # 逐个复查：一条不漏
    for sid in ids:
        assert asyncio.run(store.load(sid)) is None
    assert asyncio.run(store.list_session_history(_key("wsBig"))) == []


# ── 3. 死条目干扰 ─────────────────────────────────────────────────────


def test_dead_history_entries_short_page_still_cleans_all(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
) -> None:
    """死条目被过滤会让第一页变短（< limit）而活会话仍在后面。

    终止条件必须是空列表而不是"不足一页"：死条目挤在最前时首页 200 条原始
    条目 = 5 死 + 195 活，过滤后只剩 195 条活会话，按"不足一页即停"会漏掉
    剩下的 55 条。
    """
    client, store, _queue, _deps = env
    ids = asyncio.run(_seed(store, "wsDead", 250))
    dead_ids = asyncio.run(_plant_dead(store, "wsDead", 5))
    _create(client, "wsDead")

    resp = client.delete(_api("wsDead"))

    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted_sessions"] == 250
    assert body["failed_sessions"] == 0
    for sid in ids:
        assert asyncio.run(store.load(sid)) is None
    # 死条目在首轮枚举中被惰性 zrem，历史索引同样清空
    assert asyncio.run(store.list_session_history(_key("wsDead"))) == []
    # 惰性 GC 机制真跑：死条目确实被 zrem 出历史 ZSET（此前 fake zrem 只支持
    # 单成员，多成员调用 TypeError 被吞、死条目一直残留在 ZSET 里）
    raw = store._client._zsets.get(store._skey_history_key(_key("wsDead")), {})
    for sid in dead_ids:
        assert sid not in raw


def test_dead_wall_wide_rescan_cleans_all_live_sessions(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
) -> None:
    """死墙残余：连续 ≥ 页大小死条目排活会话前，首页全死、过滤后为空页。

    200 死 + 50 活（死条目分数更高排前）：首页 200 条全死，过滤后空页——
    空页不能立即终止（活会话还在死墙后面），必须大窗口复查翻过死墙，
    否则 50 条活会话全部残留。
    """
    client, store, _queue, _deps = env
    ids = asyncio.run(_seed(store, "wsWall", 50))
    dead_ids = asyncio.run(_plant_dead(store, "wsWall", 200))
    _create(client, "wsWall")

    resp = client.delete(_api("wsWall"))

    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted_sessions"] == 50
    assert body["failed_sessions"] == 0
    for sid in ids:
        assert asyncio.run(store.load(sid)) is None
    raw = store._client._zsets.get(store._skey_history_key(_key("wsWall")), {})
    for sid in dead_ids:
        assert sid not in raw


# ── 4. 失败计数：清理失败不阻断工作区删除 ─────────────────────────────


def test_store_enum_failure_still_deletes_workspace(
    user_root: Path,
) -> None:
    """store 整体异常（枚举都拿不到）→ 200、failed_sessions=1，目录照删。"""
    store = _ExplodingStore()
    queue = SessionQueue()
    deps = SimpleNamespace(
        session_store=store,
        session_queue=queue,
        run_presence=None,
        cleanup_working_dir_fn=None,
    )
    app = FastAPI()
    app.include_router(workspace_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: USER
    app.state.web_deps = deps
    client = TestClient(app, raise_server_exceptions=False)
    _create(client, "wsDown")
    (user_root / "wsDown" / "data.txt").write_text("x", encoding="utf-8")

    resp = client.delete(_api("wsDown"))

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["failed_sessions"] > 0
    assert not (user_root / "wsDown").exists()
    assert "wsDown" not in ws_router.load_workspace_meta(user_root)


def test_single_session_delete_failure_counted_not_blocking(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
    user_root: Path,
) -> None:
    """单条删除失败 → failed_sessions 计数、其余照删、循环不因残留 sid 空转。"""
    client, _store, _queue, _deps = env
    flaky = _FlakyStore()
    ids = asyncio.run(_seed(flaky, "wsFlaky", 10))
    flaky.fail_sid = ids[3]
    _deps.session_store = flaky
    _create(client, "wsFlaky")

    resp = client.delete(_api("wsFlaky"))

    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted_sessions"] == 9
    assert body["failed_sessions"] == 1
    for sid in ids:
        if sid == ids[3]:
            # 失败的那条残留（如实计失败，不静默），但不影响工作区删除
            assert asyncio.run(flaky.load(sid)) is not None
        else:
            assert asyncio.run(flaky.load(sid)) is None
    assert not (user_root / "wsFlaky").exists()


def test_delete_false_return_not_counted_as_deleted_or_failed(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
    user_root: Path,
) -> None:
    """delete_session 返 False（header 已失）→ 幂等无害：不计 deleted 也不计 failed。"""
    client, _store, _queue, deps = env
    store = _FalseReturnStore()
    ids = asyncio.run(_seed(store, "wsFalse", 10))
    store.skip_sid = ids[3]
    deps.session_store = store
    _create(client, "wsFalse")

    resp = client.delete(_api("wsFalse"))

    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted_sessions"] == 9
    assert body["failed_sessions"] == 0
    assert not (user_root / "wsFalse").exists()


def test_missing_session_store_counts_failure_still_deletes_workspace(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
    user_root: Path,
) -> None:
    """store 缺失（session_store=None）→ 如实计失败不假装成功，目录照删。"""
    client, _store, _queue, deps = env
    deps.session_store = None
    _create(client, "wsNoStore")
    (user_root / "wsNoStore" / "data.txt").write_text("x", encoding="utf-8")

    resp = client.delete(_api("wsNoStore"))

    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["deleted_sessions"] == 0
    assert body["failed_sessions"] >= 1
    assert not (user_root / "wsNoStore").exists()
    assert "wsNoStore" not in ws_router.load_workspace_meta(user_root)


# ── 5. 在途 run → 409 ────────────────────────────────────────────────


def test_running_run_blocks_delete(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
    user_root: Path,
) -> None:
    """内存运行态（SessionQueue 判活）：在途 run → 409，目录与会话均不删。"""
    client, store, queue, _deps = env
    ids = asyncio.run(_seed(store, "wsRun", 1))
    _create(client, "wsRun")
    # 会话 id 恒为 web:{user}:{wid}:{...}（含 :s: 变体），运行态按此键入队
    queue.get_or_create_web_runtime_projection(ids[0]).loading_active = True

    resp = client.delete(_api("wsRun"))

    assert resp.status_code == 409
    assert resp.json()["detail"] == "workspace has running sessions"
    # 目录、会话、meta 均未删
    assert (user_root / "wsRun").is_dir()
    assert asyncio.run(store.load(ids[0])) is not None
    assert "wsRun" in ws_router.load_workspace_meta(user_root)


def test_running_run_via_presence_blocks_delete(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
    user_root: Path,
) -> None:
    """跨 worker 运行态（RunPresence 心跳）：list_active 前缀命中 → 409。"""
    client, store, _queue, deps = env
    ids = asyncio.run(_seed(store, "wsP", 1))
    _create(client, "wsP")
    deps.run_presence = _StubPresence({ids[0]})

    resp = client.delete(_api("wsP"))

    assert resp.status_code == 409
    assert (user_root / "wsP").is_dir()
    assert asyncio.run(store.load(ids[0])) is not None


def test_running_bare_group_key_via_presence_blocks_delete(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
) -> None:
    """裸 group key（session_key 本身即会话 id）按整串精确判活 → 409。"""
    client, store, _queue, deps = env
    asyncio.run(_seed(store, "wsBare", 1))
    _create(client, "wsBare")
    deps.run_presence = _StubPresence({_key("wsBare")})

    resp = client.delete(_api("wsBare"))

    assert resp.status_code == 409


def test_running_run_in_other_workspace_does_not_block(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
    user_root: Path,
) -> None:
    """前缀隔离：别的工作区在跑不误伤本工作区删除（wid 前缀不互相吞并）。"""
    client, store, queue, _deps = env
    ids = asyncio.run(_seed(store, "wsGo", 1))
    asyncio.run(_seed(store, "wsGoB", 1))
    _create(client, "wsGo")
    _create(client, "wsGoB")
    queue.get_or_create_web_runtime_projection(f"{_key('wsGoB')}:s:busy").loading_active = True

    resp = client.delete(_api("wsGo"))

    assert resp.status_code == 200
    assert resp.json()["deleted_sessions"] == 1
    assert not (user_root / "wsGo").exists()
    for sid in ids:
        assert asyncio.run(store.load(sid)) is None


# ── 6. G1 顺手修复回归 ────────────────────────────────────────────────


def test_create_invalid_tier_400_without_orphan_dir(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
    user_root: Path,
) -> None:
    """非法 tier 校验前移到 mkdir 之前：400 不留孤儿目录，同 id 可重建。"""
    client, _store, _queue, _deps = env

    resp = client.post(
        "/api/workspaces", json={"id": "badtier", "sandbox_tier": "military-grade"}
    )

    assert resp.status_code == 400
    assert not (user_root / "badtier").exists()
    # 不被"已存在 409"永久封死：合法档位重建成功
    ok = client.post("/api/workspaces", json={"id": "badtier", "sandbox_tier": "strict"})
    assert ok.status_code == 200


def test_patch_reserved_id_rejected(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
    user_root: Path,
) -> None:
    """PATCH 保留 id（user_root 根下系统目录）→ 400，不给系统目录写 name 条目。"""
    client, _store, _queue, _deps = env
    (user_root / "sessions").mkdir()
    (user_root / "biz_domain").mkdir()

    for wid in ("sessions", "biz_domain"):
        resp = client.patch(_api(wid), json={"name": "改名"})
        assert resp.status_code == 400

    meta = ws_router.load_workspace_meta(user_root)
    assert "sessions" not in meta
    assert "biz_domain" not in meta


def test_delete_reserved_id_rejected(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
    user_root: Path,
) -> None:
    """DELETE 保留 id → 400：rmtree 系统目录会毁掉 sessions/ 等系统数据。"""
    client, _store, _queue, _deps = env
    (user_root / "sessions").mkdir()
    (user_root / "sessions" / "keep.txt").write_text("x", encoding="utf-8")

    resp = client.delete(_api("sessions"))

    assert resp.status_code == 400
    assert (user_root / "sessions" / "keep.txt").exists()


def test_delete_reserved_case_variants_rejected(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
    user_root: Path,
) -> None:
    """DELETE 保留 id 大小写变体（G 终审安全回归）一律 400，目录/元数据未被触碰。

    macOS APFS/Windows 上 `Default`≡`default`、`Sessions`≡`sessions`：大小写
    变体绕过精确比较直达 rmtree，会删掉默认工作区与系统目录。断言哨兵文件
    一个字节没动，尤其 `Default` delete 不删 default 工作区目录。
    """
    client, _store, _queue, _deps = env
    for d in ("default", "sessions", "biz_domain"):
        (user_root / d).mkdir()
        (user_root / d / "keep.txt").write_text("x", encoding="utf-8")

    for wid in ("Default", "DEFAULT", "Sessions", "SESSIONS", "Biz_Domain"):
        resp = client.delete(_api(wid))
        assert resp.status_code == 400

    # `Default`/`DEFAULT` delete 不删 default 工作区目录（断言目录仍在）
    assert (user_root / "default" / "keep.txt").read_text(encoding="utf-8") == "x"
    assert (user_root / "sessions" / "keep.txt").read_text(encoding="utf-8") == "x"
    assert (user_root / "biz_domain" / "keep.txt").read_text(encoding="utf-8") == "x"
    assert ws_router.load_workspace_meta(user_root) == {}


# ── 7. rmtree 双重失败语义（复验 MINOR）────────────────────────────────


def test_delete_rmtree_failure_keeps_meta_and_reports_not_ok(
    env: tuple[TestClient, FakeRedisSessionStore, SessionQueue, SimpleNamespace],
    user_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """rmtree（含复活复查）全部失败 → 200 + ``ok:false``，meta 保留、可重试。

    此前双重失败仍报 ``ok:true`` 且 meta 已删（"成功上报+目录残留+展示名
    丢失"）：残留目录失去展示名、列表里退化成裸 id 且无人再发现。失败时
    meta 不清，删除成功才清（目录可见、可重试）。
    """
    client, _store, _queue, _deps = env
    _create(client, "wsStuck")
    (user_root / "wsStuck" / "data.txt").write_text("x", encoding="utf-8")
    real_rmtree = ws_router.shutil.rmtree

    def _failing_rmtree(*_args: object, **_kwargs: object) -> None:
        # 模拟 ignore_errors=True 下的 rmtree 失败：异常被吞、目录残留
        return None

    monkeypatch.setattr(ws_router.shutil, "rmtree", _failing_rmtree)

    resp = client.delete(_api("wsStuck"))

    # HTTP 仍 200 + ok:false（前端按 ok 分支提示重试，保持兼容）
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    # 目录残留、meta 保留：展示名不丢，列表可见、可重试
    assert (user_root / "wsStuck" / "data.txt").read_text(encoding="utf-8") == "x"
    assert "wsStuck" in ws_router.load_workspace_meta(user_root)

    # 修好后重试：rmtree 成功（复查目录不存在）才清 meta
    monkeypatch.setattr(ws_router.shutil, "rmtree", real_rmtree)
    retry = client.delete(_api("wsStuck"))
    assert retry.status_code == 200
    assert retry.json()["ok"] is True
    assert not (user_root / "wsStuck").exists()
    assert "wsStuck" not in ws_router.load_workspace_meta(user_root)
