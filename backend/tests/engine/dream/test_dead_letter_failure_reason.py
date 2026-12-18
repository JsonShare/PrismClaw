"""死信 ``last_error`` 必须携带失败原因。

背景：线上 Redis db15 的 ``prismClaw:dream:dispatch:dead-letter`` 里存在
``attempt_count=3`` 且 ``last_error=""`` 的记录。查证根因有两层：

1. ``InProcessDreamBoundary.run_dispatched_job`` 用 ``except Exception:
   return False`` 吞掉异常，``DreamDispatcher._process_and_finalize`` 的
   ``except Exception as exc: failure_reason = str(exc)`` 因此永远不执行，
   ``fail(job, reason=None)`` 落到 ``"last_error": normalized_reason or ""``。
2. scheduler 缺失时 ``return False`` 同样没有任何可诊断信息。

结果：夜间任务重试 3 次全失败，运维看不到任何错误内容。这里锁住修复。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest

from prismclaw.engine.dream.dispatch.dispatch import DreamDispatchConsumer
from prismclaw.engine.dream.runtime_client import InProcessDreamBoundary
from prismclaw.schema.agent.dream import DreamDispatchJob

_ProcessJob = Callable[[DreamDispatchJob], Awaitable[None]]


def _job() -> DreamDispatchJob:
    return DreamDispatchJob(
        stream_id="1-0",
        session_key="web:admin:default",
        job_kind="nightly",
        enqueued_at=0.0,
        attempt_count=0,
    )


class _RecordingQueue:
    """只记录 ack/fail 调用的最小替身。"""

    def __init__(self) -> None:
        self.acked: list[DreamDispatchJob] = []
        self.failed: list[tuple[DreamDispatchJob, str | None]] = []

    async def _record_audit(self, _event: str, _job: DreamDispatchJob) -> None:
        return

    async def ack(self, job: DreamDispatchJob) -> None:
        self.acked.append(job)

    async def fail(self, job: DreamDispatchJob, *, reason: str | None = None) -> None:
        self.failed.append((job, reason))


class _NoopTaskManager:
    def spawn(self, *args: object, **kwargs: object) -> None:  # pragma: no cover - 本测试不派发
        raise AssertionError("should not spawn")


def _consumer(queue: _RecordingQueue, process_job: _ProcessJob) -> DreamDispatchConsumer:
    return DreamDispatchConsumer(
        queue=queue,  # type: ignore[arg-type]
        task_manager=_NoopTaskManager(),  # type: ignore[arg-type]
        consumer_name="test",
        process_job=process_job,
    )


# ── 第一层：boundary 不得吞异常 ──────────────────────────────────────


class _RaisingScheduler:
    async def run_dispatched_job(self, _job: DreamDispatchJob) -> bool:
        raise ValueError("nightly compile exploded")


async def test_boundary_propagates_scheduler_exception() -> None:
    boundary = InProcessDreamBoundary(scheduler=_RaisingScheduler(), review_service=object())
    with pytest.raises(ValueError, match="nightly compile exploded"):
        await boundary.run_dispatched_job(_job())


async def test_boundary_raises_when_scheduler_missing() -> None:
    boundary = InProcessDreamBoundary(scheduler=None, review_service=object())
    with pytest.raises(RuntimeError, match="scheduler unavailable"):
        await boundary.run_dispatched_job(_job())


async def test_boundary_raises_when_scheduler_lacks_runner() -> None:
    class _SchedulerWithoutRunner:
        pass

    boundary = InProcessDreamBoundary(scheduler=_SchedulerWithoutRunner(), review_service=object())
    with pytest.raises(RuntimeError, match="run_dispatched_job unavailable"):
        await boundary.run_dispatched_job(_job())


# ── 第二层：异常在 dispatcher 侧落进 last_error ──────────────────────


async def test_failure_reason_reaches_dead_letter() -> None:
    queue = _RecordingQueue()

    async def _boom(_job: DreamDispatchJob) -> bool:
        raise ValueError("nightly compile exploded")

    await _consumer(queue, _boom)._process_and_finalize(_job())

    assert queue.acked == []
    assert len(queue.failed) == 1
    _, reason = queue.failed[0]
    assert reason == "nightly compile exploded", (
        "失败原因没有传到 fail()，死信 last_error 会再次变成空串"
    )


async def test_false_result_still_recorded_without_reason() -> None:
    """返回 False（未抛异常）时 reason 仍为 None —— 这是既有语义，
    修复后此类路径应改为抛异常，这里锁住现状以免误改。"""
    queue = _RecordingQueue()

    async def _false(_job: DreamDispatchJob) -> bool:
        return False

    await _consumer(queue, _false)._process_and_finalize(_job())

    assert queue.acked == []
    assert queue.failed == [(_job(), None)]


async def test_success_acks_without_fail() -> None:
    queue = _RecordingQueue()

    async def _ok(_job: DreamDispatchJob) -> bool:
        return True

    await _consumer(queue, _ok)._process_and_finalize(_job())

    assert len(queue.acked) == 1
    assert queue.failed == []
