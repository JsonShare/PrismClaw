"""工作区改名（G1）与创建语义修正的接口层测试。

锁定的不变量：

  1. 改名只改 ``workspaces.json`` 的展示名：``created_at_ms``/``sandbox_tier``
     不变，目录名与目录内文件不动；
  2. ``default`` 不可改名（400）、目录不存在 404、路径存在非目录 409、
     非法名称（空 / 超 64 / 非法字符）400 且不落盘；
  3. 无 meta 的历史目录改名不伪造 ``created_at_ms``，列表排序不跳变；
  4. ``POST`` 同 id 已存在 → 409 且不重置 ``created_at_ms``（创建语义修正回归）；
  5. ``_workspace_meta_write_lock`` 覆盖 load→modify→save 整个 RMW：
     并发改名 / 创建不互相覆盖 meta 条目。
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi import HTTPException, Request

from prismclaw.app.web.routers import workspace as ws_router

USER_ID = "alice"

_REQ = Request({"type": "http", "method": "GET", "path": "/api/workspaces", "headers": []})


@pytest.fixture()
def user_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(ws_router, "resolve_user_root", lambda uid: tmp_path / f"web_{uid}")
    root = tmp_path / f"web_{USER_ID}"
    root.mkdir(parents=True)
    return root


def _meta() -> dict[str, dict[str, str]]:
    return ws_router.load_workspace_meta(ws_router.resolve_user_root(USER_ID))


async def _create(
    wid: str,
    *,
    name: str | None = None,
    tier: str | None = None,
) -> ws_router.WorkspaceResponse:
    return await ws_router.create_workspace(
        ws_router.CreateWorkspaceRequest(id=wid, name=name, sandbox_tier=tier),
        _REQ,
        USER_ID,
    )


async def _rename(wid: str, name: str) -> ws_router.WorkspaceResponse:
    return await ws_router.rename_workspace(
        wid,
        ws_router.RenameWorkspaceRequest(name=name),
        _REQ,
        USER_ID,
    )


async def _listed() -> list[tuple[str, str]]:
    res = await ws_router.list_workspaces(_REQ, USER_ID)
    return [(w.id, w.name) for w in res.workspaces]


# ── 改名基本语义 ─────────────────────────────────────────────────────


async def test_rename_updates_listed_name_and_preserves_meta(user_root: Path) -> None:
    """改名后列表返回新名称；created_at_ms / sandbox_tier 不变；目录与文件不动。"""
    await _create("proj", name="旧名字", tier="strict")
    ws_dir = user_root / "proj"
    (ws_dir / "data.txt").write_text("hi", encoding="utf-8")
    created_before = _meta()["proj"]["created_at_ms"]

    resp = await _rename("proj", "新名字")
    assert resp.workspace.id == "proj"
    assert resp.workspace.name == "新名字"
    assert resp.workspace.sandbox_tier == "strict"

    assert ("proj", "新名字") in await _listed()
    after = _meta()["proj"]
    assert after["name"] == "新名字"
    assert after["created_at_ms"] == created_before
    assert after["sandbox_tier"] == "strict"
    # 不动目录名、不动目录内文件
    assert ws_dir.is_dir()
    assert (ws_dir / "data.txt").read_text(encoding="utf-8") == "hi"


async def test_rename_default_rejected(user_root: Path) -> None:
    with pytest.raises(HTTPException) as exc:
        await _rename("default", "改名")
    assert exc.value.status_code == 400


async def test_rename_missing_workspace_returns_404(user_root: Path) -> None:
    with pytest.raises(HTTPException) as exc:
        await _rename("nope", "改名")
    assert exc.value.status_code == 404


async def test_rename_path_that_is_not_dir_returns_409(user_root: Path) -> None:
    (user_root / "odd").write_text("x", encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        await _rename("odd", "改名")
    assert exc.value.status_code == 409


@pytest.mark.parametrize(
    "bad",
    ["", "   ", "名" * 65, "a/b", "a.b", "a!b", "<script>", "a\nb", "a\tb", "a\r\nb"],
)
async def test_rename_invalid_name_returns_400(user_root: Path, bad: str) -> None:
    """空名 / 超 64 字符 / 含非法字符（含换行、制表）一律 400，且不落盘。

    换行/制表收紧回归：空白只收半角/全角空格（`[ 　]`），不收 `\\s` 全集，
    与前端 validateWorkspaceName 逐字一致。
    """
    await _create("proj", name="旧名字")
    with pytest.raises(HTTPException) as exc:
        await _rename("proj", bad)
    assert exc.value.status_code == 400
    assert _meta()["proj"]["name"] == "旧名字"


async def test_rename_name_with_spaces_allowed(user_root: Path) -> None:
    """正用例：半角/全角空格仍合法（收紧只去掉换行/制表等控制空白）。"""
    await _create("proj", name="旧名字")
    resp = await _rename("proj", "新 名字　甲 乙")
    assert resp.workspace.name == "新 名字　甲 乙"


# ── 历史遗留目录（meta 无条目）────────────────────────────────────────


async def test_rename_legacy_dir_without_meta_keeps_ordering(user_root: Path) -> None:
    """无 meta 的历史目录改名：只写 name、不伪造 created_at_ms，排序不跳变。"""
    (user_root / "ws-a").mkdir()
    (user_root / "ws-b").mkdir()

    await _rename("ws-a", "zzz")

    meta = _meta()
    assert meta["ws-a"]["name"] == "zzz"
    assert "created_at_ms" not in meta["ws-a"]

    custom = [(i, n) for i, n in await _listed() if i != "default"]
    # ws-a 先建（birth time 更早），改名不改变先后——若伪造了 created_at_ms，
    # "zzz" 会被排到 ws-b 之后，这里锁住排序不跳变。
    assert custom == [("ws-a", "zzz"), ("ws-b", "ws-b")]


# ── 创建语义修正（POST 同 id → 409）──────────────────────────────────


async def test_create_same_id_returns_409_and_keeps_created_at(user_root: Path) -> None:
    await _create("dup", name="第一次")
    before = _meta()["dup"]

    with pytest.raises(HTTPException) as exc:
        await _create("dup", name="第二次")
    assert exc.value.status_code == 409
    assert _meta()["dup"] == before  # created_at_ms 不变、name 不被覆盖


async def test_create_path_that_is_not_dir_returns_409(user_root: Path) -> None:
    (user_root / "odd").write_text("x", encoding="utf-8")
    with pytest.raises(HTTPException) as exc:
        await _create("odd", name="怪")
    assert exc.value.status_code == 409


# ── 保留 id 大小写变体（G 终审安全回归）────────────────────────────────

# macOS APFS/Windows 上 `Default`≡`default`、`Sessions`≡`sessions`——大小写
# 变体经 casefold 后命中保留名，必须 400 拒绝（不映射成 default）。
_CASE_VARIANTS = ("Default", "DEFAULT", "Sessions", "SESSIONS", "Biz_Domain")


async def test_create_reserved_case_variants_rejected(user_root: Path) -> None:
    """create：大小写变体一律 400，目录与 meta 未被触碰。"""
    before = sorted(p.name for p in user_root.iterdir())
    for wid in _CASE_VARIANTS:
        with pytest.raises(HTTPException) as exc:
            await _create(wid, name="变体")
        assert exc.value.status_code == 400
    assert sorted(p.name for p in user_root.iterdir()) == before
    assert _meta() == {}


async def test_patch_reserved_case_variants_rejected(user_root: Path) -> None:
    """patch：大小写变体一律 400，不给系统目录/default 写 name 条目。"""
    for wid in _CASE_VARIANTS:
        with pytest.raises(HTTPException) as exc:
            await _rename(wid, "改名")
        assert exc.value.status_code == 400
    assert _meta() == {}


async def test_list_excludes_reserved_case_variant_dirs(user_root: Path) -> None:
    """列表过滤同步 casefold：`Sessions`/`Default`/`Biz_Domain` 目录不得被列为工作区。"""
    (user_root / "Sessions").mkdir()
    (user_root / "Default").mkdir()
    (user_root / "Biz_Domain").mkdir()
    (user_root / "MyWs").mkdir()

    ids = [i for i, _n in await _listed()]
    assert ids == ["default", "MyWs"]


async def test_normal_id_keeps_original_case(user_root: Path) -> None:
    """普通合法 id 大小写原样存取：`MyWs` 不被 casefold 成别的 id。"""
    resp = await _create("MyWs", name="我的")
    assert resp.workspace.id == "MyWs"
    assert (user_root / "MyWs").is_dir()
    assert ("MyWs", "我的") in await _listed()
    assert "MyWs" in _meta()


# ── 并发安全（写锁覆盖 RMW）──────────────────────────────────────────


def _run_in_threads(*targets: Callable[[], None]) -> list[BaseException]:
    """并发起跑若干线程并收集线程内异常（线程异常不会自动冒泡到断言）。"""
    errors: list[BaseException] = []
    barrier = threading.Barrier(len(targets))

    def wrap(fn: Callable[[], None]) -> None:
        try:
            barrier.wait(timeout=5)
            fn()
        except BaseException as err:  # noqa: BLE001 - 异常必须带回主线程断言
            errors.append(err)

    threads = [threading.Thread(target=wrap, args=(t,)) for t in targets]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return errors


def test_concurrent_renames_do_not_lose_meta(user_root: Path) -> None:
    """两条改名并发：互不覆盖对方条目（写锁覆盖 load→modify→save）。"""
    asyncio.run(_create("ws-one", name="一"))
    asyncio.run(_create("ws-two", name="二"))

    def renamer(wid: str, name: str) -> None:
        for i in range(30):
            asyncio.run(_rename(wid, f"{name}{i}"))

    errors = _run_in_threads(
        lambda: renamer("ws-one", "改名一"),
        lambda: renamer("ws-two", "改名二"),
    )
    assert errors == []

    meta = _meta()
    assert meta["ws-one"]["name"] == "改名一29"
    assert meta["ws-two"]["name"] == "改名二29"


def test_concurrent_rename_and_create_do_not_lose_meta(user_root: Path) -> None:
    """改名 + 创建并发：新建条目与改名条目互不覆盖。"""
    asyncio.run(_create("ws-one", name="一"))

    def renamer() -> None:
        for i in range(30):
            asyncio.run(_rename("ws-one", f"改名{i}"))

    def creator() -> None:
        for i in range(30):
            asyncio.run(_create(f"new-{i}", name=f"新建{i}"))

    errors = _run_in_threads(renamer, creator)
    assert errors == []

    meta = _meta()
    assert meta["ws-one"]["name"] == "改名29"
    missing = [f"new-{i}" for i in range(30) if f"new-{i}" not in meta]
    assert missing == []


def _race_rename_delete_once(wid: str) -> None:
    """单轮 rename×delete 对撞：两线程并发跑完一轮（结果断言在调用方）。"""

    def renamer() -> None:
        try:
            asyncio.run(_rename(wid, "改名后"))
        except HTTPException as exc:
            # delete 先完成：锁内复查目录已删 → 404，合法交错结果
            assert exc.status_code == 404

    def deleter() -> None:
        asyncio.run(ws_router.delete_workspace(wid, _REQ, USER_ID))

    errors = _run_in_threads(renamer, deleter)
    assert errors == []


def test_concurrent_rename_and_delete_leave_no_ghost_meta(user_root: Path) -> None:
    """rename 与 delete 并发：不产生无目录的幽灵 meta 条目（G 终审）。

    幽灵窗口：delete 完成 rmtree 后 rename 仍写入 meta 条目——目录没了、
    条目还在。修复后 rename 的目录存在性判断在写锁内（目录已删 → 404 不写）、
    delete 的 meta 清理在 rmtree 之后的写锁内，任意交错都收敛到
    「无目录 = 无条目」。循环多轮抬高交错概率。
    """
    for i in range(20):
        wid = f"ws-race{i}"
        asyncio.run(_create(wid, name=f"工作区{i}"))

        _race_rename_delete_once(wid)

        meta = _meta()
        assert wid not in meta, f"round {i}: 幽灵 meta 条目（目录已删但条目仍在）"
        assert not (user_root / wid).exists(), f"round {i}: 目录残留"
