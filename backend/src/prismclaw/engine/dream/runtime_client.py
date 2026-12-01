from __future__ import annotations

import logging
import time
from typing import Protocol

from prismclaw.engine.dream.dispatch.boundary import DreamEnqueueResult
from prismclaw.engine.dream.dispatch.dispatch import DreamDispatchJob
from prismclaw.schema.dream.dream import DreamStateStore
from prismclaw.schema.dream.dream_types import DreamSessionState


class DreamSchedulerPort(Protocol):
    """Dream 调度端口：进程内边界通过它触发活动标记与派发执行。"""

    async def mark_activity(self, session_key: str, *, dirty_delta: int = 1) -> object: ...
    async def enqueue_nightly(self, session_key: str) -> object: ...
    async def run_dispatched_job(self, job: DreamDispatchJob) -> bool: ...


logger = logging.getLogger(__name__)


class NullDreamBoundary:
    def is_available(self) -> bool:
        return False

    async def mark_activity(self, session_key: str, *, dirty_delta: int = 1) -> DreamEnqueueResult:
        _ = dirty_delta
        return DreamEnqueueResult(
            status="unavailable",
            operation="mark_activity",
            session_key=session_key,
            detail="dream runtime unavailable",
        )

    async def enqueue_nightly(self, session_key: str) -> DreamEnqueueResult:
        return DreamEnqueueResult(
            status="unavailable",
            operation="enqueue_nightly",
            session_key=session_key,
            detail="dream runtime unavailable",
        )

    async def run_dispatched_job(self, _job: DreamDispatchJob) -> bool:
        return False


class InProcessDreamBoundary:
    def __init__(
        self,
        *,
        scheduler: DreamSchedulerPort | None,
        review_service: object,
        state_store: DreamStateStore | None = None,
    ) -> None:
        self._scheduler = scheduler
        self._review_service = review_service
        self._state_store = state_store

    def is_available(self) -> bool:
        return self._review_service is not None or self._scheduler is not None

    async def mark_activity(self, session_key: str, *, dirty_delta: int = 1) -> DreamEnqueueResult:
        scheduler = self._scheduler
        if scheduler is None:
            result = DreamEnqueueResult(
                status="unavailable",
                operation="mark_activity",
                session_key=session_key,
                detail="scheduler unavailable",
            )
            await self._record_enqueue_result(result)
            return result
        fn = getattr(scheduler, "mark_activity", None)
        if not callable(fn):
            result = DreamEnqueueResult(
                status="unavailable",
                operation="mark_activity",
                session_key=session_key,
                detail="scheduler mark_activity unavailable",
            )
            await self._record_enqueue_result(result)
            return result
        try:
            await fn(session_key, dirty_delta=dirty_delta)
            return DreamEnqueueResult(
                status="accepted",
                operation="mark_activity",
                session_key=session_key,
            )
        except Exception:
            logger.warning("dream mark_activity failed for %s", session_key, exc_info=True)
            result = DreamEnqueueResult(
                status="failed",
                operation="mark_activity",
                session_key=session_key,
                detail="scheduler mark_activity failed",
            )
            await self._record_enqueue_result(result)
            return result

    async def enqueue_nightly(self, session_key: str) -> DreamEnqueueResult:
        scheduler = self._scheduler
        if scheduler is None:
            result = DreamEnqueueResult(
                status="unavailable",
                operation="enqueue_nightly",
                session_key=session_key,
                detail="scheduler unavailable",
            )
            await self._record_enqueue_result(result)
            return result
        fn = getattr(scheduler, "enqueue_nightly", None)
        if not callable(fn):
            result = DreamEnqueueResult(
                status="unavailable",
                operation="enqueue_nightly",
                session_key=session_key,
                detail="scheduler enqueue_nightly unavailable",
            )
            await self._record_enqueue_result(result)
            return result
        try:
            await fn(session_key)
            return DreamEnqueueResult(
                status="accepted",
                operation="enqueue_nightly",
                session_key=session_key,
            )
        except Exception:
            logger.warning("dream enqueue_nightly failed for %s", session_key, exc_info=True)
            result = DreamEnqueueResult(
                status="failed",
                operation="enqueue_nightly",
                session_key=session_key,
                detail="scheduler enqueue_nightly failed",
            )
            await self._record_enqueue_result(result)
            return result

    async def _record_enqueue_result(self, result: DreamEnqueueResult) -> None:
        """Persist an enqueue outcome that the scheduler did not persist itself.

        Only invoked on the unavailable/failed paths: when the scheduler accepts
        the enqueue it already writes ``last_enqueue_*_status='accepted'`` into
        the state store, so the success path returns without a redundant write.
        """
        store = self._state_store
        if store is None:
            return
        try:
            now = time.time()
            state = await store.get(result.session_key) or DreamSessionState(
                session_key=result.session_key
            )
            if result.operation == "mark_activity":
                state.last_enqueue_activity_at = now
                state.last_enqueue_activity_status = result.status
                state.last_enqueue_activity_detail = result.detail
            else:
                state.last_enqueue_nightly_at = now
                state.last_enqueue_nightly_status = result.status
                state.last_enqueue_nightly_detail = result.detail
            await store.put(state)
        except Exception:
            logger.warning(
                "dream enqueue result record failed for %s", result.session_key, exc_info=True
            )

    async def run_dispatched_job(self, job: DreamDispatchJob) -> bool:
        """执行一个已派发的梦境任务。

        失败原因必须上抛，不能在这里吞掉：调用方
        ``DreamDispatcher._process_and_finalize`` 依赖捕获异常来填充死信的
        ``last_error``。此前 ``except Exception: return False`` 让异常在此终止，
        dispatch 侧的 ``except Exception as exc: failure_reason = str(exc)``
        永远不执行，死信 ``last_error`` 恒为空串 —— 结果就是夜间任务重试 3 次
        全失败，运维拿不到任何错误信息（线上实测到 3 条这样的死信 record）。

        两个 ``scheduler`` 缺失分支同样抛错而非返回 False：它们是**配置缺失**，
        与「任务执行失败」是不同故障，静默返回 False 会让死信里没有任何线索。
        """
        scheduler = self._scheduler
        if scheduler is None:
            raise RuntimeError("dream scheduler unavailable")
        run = getattr(scheduler, "run_dispatched_job", None)
        if not callable(run):
            raise RuntimeError("scheduler.run_dispatched_job unavailable")
        return bool(await run(job))
