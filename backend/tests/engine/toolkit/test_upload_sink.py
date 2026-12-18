"""LocalSink 的落点与返回值契约。

``commit()`` 返回的路径以 ``workspace_root`` 为基准（前端与附件解析都按它
拼接），而 ``begin()`` 的安全边界也是这个根。两者必须同源——历史上
``begin()`` 用未 resolve 的路径、``commit()`` 又拼了 ``resolve()``，
在 macOS（``/var`` 是 ``/private/var`` 的符号链接）上 commit 必然抛
``ValueError``，而文件其实已经落盘，形成"写成功但报失败"。
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest

from prismclaw.engine.toolkit.file.upload_pipeline import InvalidPathError, LocalSink


@pytest.mark.asyncio
async def test_commit_returns_path_relative_to_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "web_alice" / "default"
    dest = ws / "sessions" / "s1" / "uploads"
    dest.mkdir(parents=True)

    sink = LocalSink(ws, dest)
    await sink.begin("u1", "a.txt", 3)
    await sink.write_chunk("u1", 1, b"abc")
    result = await sink.commit("u1")

    assert result["path"] == "sessions/s1/uploads/a.txt"
    assert result["size"] == 3
    assert (dest / "a.txt").read_bytes() == b"abc"


@pytest.mark.asyncio
async def test_commit_survives_symlinked_tmp_path(tmp_path: Path) -> None:
    """macOS 上 tmp_path 常在 /var 下（符号链接到 /private/var）。

    begin/commit 必须用同一套 resolve 语义，否则就是上面那个崩溃。
    这里显式用 resolve 前的路径构造，复现真实调用方的行为。
    """
    ws = tmp_path / "web_alice" / "default"
    (ws / "uploads").mkdir(parents=True)
    unresolved_ws = Path(str(ws))  # 保持未 resolve 的写法
    unresolved_dest = Path(str(ws / "uploads"))

    sink = LocalSink(unresolved_ws, unresolved_dest)
    await sink.begin("u1", "b.txt", 3)
    await sink.write_chunk("u1", 1, b"xyz")
    assert (await sink.commit("u1"))["path"] == "uploads/b.txt"


def test_dest_root_outside_workspace_rejected(tmp_path: Path) -> None:
    """biz_domain 与工作区同级，不在 workspace_root 内——构造期就该拒绝。"""
    user_root = tmp_path / "web_alice"
    ws = user_root / "default"
    biz_inbox = user_root / "biz_domain" / "medical" / "inbox" / "r1"
    ws.mkdir(parents=True)
    biz_inbox.mkdir(parents=True)

    with pytest.raises(InvalidPathError, match="不在工作区"):
        LocalSink(ws, biz_inbox)


@pytest.mark.asyncio
async def test_begin_neutralizes_traversal(tmp_path: Path) -> None:
    """``..`` 被剥离而非报错：文件必须仍落在 dest_root 之内。"""
    ws = tmp_path / "web_alice" / "default"
    dest = ws / "uploads"
    dest.mkdir(parents=True)
    sink = LocalSink(ws, dest)

    await sink.begin("u1", "../escape.txt", 3)
    await sink.write_chunk("u1", 1, b"abc")
    result = await sink.commit("u1")

    written = (ws / result["path"]).resolve()
    written.relative_to(dest.resolve())  # 仍在 dest_root 内
    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.asyncio
async def test_duplicate_name_does_not_overwrite(tmp_path: Path) -> None:
    ws = tmp_path / "web_alice" / "default"
    dest = ws / "uploads"
    dest.mkdir(parents=True)

    sink = LocalSink(ws, dest)
    for idx, payload in ((1, b"first"), (2, b"second")):
        await sink.begin(f"u{idx}", "same.txt", len(payload))
        await sink.write_chunk(f"u{idx}", 1, payload)
        await sink.commit(f"u{idx}")

    files = sorted(p.name for p in dest.iterdir())
    assert len(files) == 2
    assert "same.txt" in files


def _race_begin_same_name_once(ws: Path, dest: Path, round_no: int) -> None:
    """单轮并发同名 begin 对撞：清场后两线程同时落同名文件并断言互不覆盖。"""
    for stale in dest.iterdir():
        stale.unlink()
    sink = LocalSink(ws, dest)
    results: dict[str, str] = {}
    errors: list[BaseException] = []
    barrier = threading.Barrier(2)

    def worker(uid: str, payload: bytes) -> None:
        try:
            barrier.wait(timeout=5)

            async def run() -> None:
                await sink.begin(uid, "same.txt", len(payload))
                await sink.write_chunk(uid, 1, payload)
                results[uid] = (await sink.commit(uid))["path"]

            asyncio.run(run())
        except BaseException as err:  # noqa: BLE001 - 异常必须带回主线程断言
            errors.append(err)

    threads = [
        threading.Thread(target=worker, args=("u1", b"first")),
        threading.Thread(target=worker, args=("u2", b"second")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert errors == [], f"round {round_no}: {errors}"
    # 两个落点不同（同名去重生效），且各写各的、互不覆盖
    assert sorted(results.values()) == ["uploads/same (1).txt", "uploads/same.txt"], (
        f"round {round_no}: {results}"
    )
    contents = sorted(p.read_bytes() for p in dest.iterdir())
    assert contents == [b"first", b"second"], f"round {round_no}: {contents}"


def test_concurrent_begin_same_name_claims_distinct_dests(tmp_path: Path) -> None:
    """两线程同时 begin 同名：O_EXCL 原子占位保证落点不同、互不覆盖。

    旧实现是 check-then-open（`_unique_dest` 判 exists 后 `dest.open("wb")`），
    并发同名上传会双双命中同一落点、后写覆盖先写（跨请求 TOCTOU）。循环多轮
    抬高交错概率，每轮断言两个落点不同且各自内容完整。
    """
    ws = tmp_path / "web_alice" / "default"
    dest = ws / "uploads"
    dest.mkdir(parents=True)

    for round_no in range(10):
        _race_begin_same_name_once(ws, dest, round_no)
