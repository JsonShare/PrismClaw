from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
    from prismclaw.schema.session.types import SessionTree

from prismclaw.engine.execution.checkpoint import RunSnapshot
from prismclaw.schema.agent.task_types import TaskSpec

logger = logging.getLogger(__name__)


class _OwnershipStore(Protocol):
    """run ownership store 的内部最小视图（deps 暴露的 Protocol 未覆盖全部方法）。"""

    def make_record(
        self,
        *,
        run_id: str,
        session_id: str,
        owner_worker_id: str,
        snapshot_cursor: str,
        last_safe_boundary: str,
    ) -> object: ...

    async def claim(self, record: object) -> bool: ...

    async def takeover(self, record: object, *, expected_owner_worker_id: str) -> bool: ...

    async def get(self, run_id: str) -> object: ...

    async def heartbeat(self, record: object) -> bool: ...

    async def release(self, run_id: str, owner_worker_id: str) -> None: ...


@dataclass
class _RunOwnershipLease:
    run_id: str
    owner_worker_id: str
    stop_event: asyncio.Event
    task: asyncio.Task[None]
    # 释放幂等标记：teardown 可能因异常路径或未来双调用被触发多次，
    # 只有首次调用真正 stop heartbeat + 释放 store 记录。
    _released: bool = False


async def _claim_run_ownership(
    snapshot: RunSnapshot, deps: AgentRunnerDeps
) -> _RunOwnershipLease | None:
    store = cast(
        "_OwnershipStore | None",
        deps.persistence.run_ownership_store if deps.persistence is not None else None,
    )
    run_id = snapshot.run_state.run_id or ""
    owner_worker_id = snapshot.worker_id or getattr(deps, "worker_id", None) or ""
    if store is None or not run_id or not owner_worker_id:
        return None
    snapshot.worker_id = owner_worker_id
    record = store.make_record(
        run_id=run_id,
        session_id=snapshot.run_state.session_id,
        owner_worker_id=owner_worker_id,
        snapshot_cursor=snapshot.snapshot_cursor,
        last_safe_boundary=str(snapshot.last_safe_boundary),
    )
    claimed = await store.claim(record)
    if not claimed:
        existing = await store.get(run_id)
        existing_owner = getattr(existing, "owner_worker_id", "unknown")
        raise RuntimeError(
            f"run ownership conflict for run_id={run_id}: existing_owner={existing_owner}"
        )
    stop_event = asyncio.Event()
    task = asyncio.create_task(
        _run_ownership_heartbeat_loop(store, snapshot=snapshot, stop_event=stop_event),
        name=f"run-ownership:{run_id}",
    )
    return _RunOwnershipLease(
        run_id=run_id,
        owner_worker_id=owner_worker_id,
        stop_event=stop_event,
        task=task,
    )


async def _takeover_run_ownership(
    snapshot: RunSnapshot,
    deps: AgentRunnerDeps,
    *,
    expected_owner_worker_id: str,
) -> _RunOwnershipLease | None:
    store = cast(
        "_OwnershipStore | None",
        deps.persistence.run_ownership_store if deps.persistence is not None else None,
    )
    run_id = snapshot.run_state.run_id or ""
    owner_worker_id = snapshot.worker_id or getattr(deps, "worker_id", None) or ""
    if store is None or not run_id or not owner_worker_id:
        return None
    snapshot.worker_id = owner_worker_id
    record = store.make_record(
        run_id=run_id,
        session_id=snapshot.run_state.session_id,
        owner_worker_id=owner_worker_id,
        snapshot_cursor=snapshot.snapshot_cursor,
        last_safe_boundary=str(snapshot.last_safe_boundary),
    )
    taken = await store.takeover(record, expected_owner_worker_id=expected_owner_worker_id)
    if not taken:
        existing = await store.get(run_id)
        existing_owner = getattr(existing, "owner_worker_id", "unknown")
        raise RuntimeError(
            f"run takeover conflict for run_id={run_id}: existing_owner={existing_owner}"
        )
    stop_event = asyncio.Event()
    task = asyncio.create_task(
        _run_ownership_heartbeat_loop(store, snapshot=snapshot, stop_event=stop_event),
        name=f"run-ownership:{run_id}",
    )
    return _RunOwnershipLease(
        run_id=run_id,
        owner_worker_id=owner_worker_id,
        stop_event=stop_event,
        task=task,
    )


async def _run_ownership_heartbeat_loop(
    store: _OwnershipStore, *, snapshot: RunSnapshot, stop_event: asyncio.Event
) -> None:
    interval = max(1, int(getattr(store, "heartbeat_interval_seconds", 30)))
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            break
        except TimeoutError:
            try:
                record = store.make_record(
                    run_id=snapshot.run_state.run_id or "",
                    session_id=snapshot.run_state.session_id,
                    owner_worker_id=snapshot.worker_id or "",
                    snapshot_cursor=snapshot.snapshot_cursor,
                    last_safe_boundary=str(snapshot.last_safe_boundary),
                )
                refreshed = await store.heartbeat(record)
                if not refreshed:
                    logger.warning(
                        "run ownership heartbeat lost ownership for run_id=%s owner=%s",
                        snapshot.run_state.run_id,
                        snapshot.worker_id,
                    )
                    return
            except Exception:
                logger.warning(
                    "run ownership heartbeat failed for run_id=%s owner=%s",
                    snapshot.run_state.run_id,
                    snapshot.worker_id,
                    exc_info=True,
                )


async def _release_run_ownership(lease: _RunOwnershipLease | None, deps: AgentRunnerDeps) -> None:
    if lease is None or lease._released:
        return
    lease._released = True
    lease.stop_event.set()
    try:
        await lease.task
    except Exception:
        logger.warning("run ownership heartbeat task shutdown failed", exc_info=True)
    store = cast(
        "_OwnershipStore | None",
        deps.persistence.run_ownership_store if deps.persistence is not None else None,
    )
    if store is None:
        return
    try:
        await store.release(lease.run_id, lease.owner_worker_id)
    except Exception:
        logger.warning(
            "failed to release run ownership for run_id=%s owner=%s",
            lease.run_id,
            lease.owner_worker_id,
            exc_info=True,
        )


def _restore_task_spec_from_tree(
    tree: SessionTree, task_id: str | None = None
) -> TaskSpec | None:
    """从唯一的 task_spec_snapshot 事件恢复指定任务，禁止跨 task 取最新。"""
    from prismclaw.schema.session.projection import SessionProjectionEngine

    specs = SessionProjectionEngine(tree).task.get_task_specs(strict=True)
    if task_id is not None:
        specs = [spec for spec in specs if spec.task_id == task_id]
    return specs[-1] if specs else None
