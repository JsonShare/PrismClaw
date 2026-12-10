"""Detached bash 的 run 内对账：工具结果登记、runtime 查询与有界等待。

本模块不做完成裁决，也不把 runtime IO 带进 ``CompletionKernel``。
状态存放在唯一的 ``CompletionState.jobs``；快照只保存最小身份/终态。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from prismclaw.schema.agent.task_runtime import BackgroundJobState

if TYPE_CHECKING:
    from prismclaw.engine.execution.loop.runtime import LoopRuntime

logger = logging.getLogger(__name__)

_TERMINAL = frozenset({"completed", "failed", "timeout"})


def budget_allows_job_io(rt: LoopRuntime) -> bool:
    """只用于跳过额外 IO；是否终止仍由 CompletionKernel/BudgetPolicy 决定。"""
    from prismclaw.engine.execution.control.budget import (
        BudgetPhase,
        BudgetState,
        clock_now_for_origin,
    )

    decision = rt.budget_policy.evaluate(
        BudgetState.of(rt.run_state.loop_state),
        phase=BudgetPhase.DECIDE,
        now=clock_now_for_origin(
            getattr(rt, "run_started", 0.0)
            or rt.run_state.loop_state.started_at
        ),
    )
    return decision.stop_reason is None


def _runtime_scope(rt: LoopRuntime) -> tuple[Any, str] | None:
    tool_ctx = rt.tool_ctx
    runtime = getattr(tool_ctx, "runtime", None)
    root = getattr(tool_ctx, "workspace_root", "") or str(rt.tool_workspace_path or "")
    if runtime is None or not root:
        return None
    return runtime, root


async def _query_one(
    rt: LoopRuntime,
    job: BackgroundJobState,
    scope: tuple[Any, str] | None,
    query_timeout: float,
) -> None:
    state = rt.completion_state
    assert state is not None
    if scope is None:
        state.observe_job(job.model_copy(update={"status": "unknown"}))
        return
    runtime, root = scope
    if not job.run_id:
        state.observe_job(job.model_copy(update={"status": "unknown"}))
        return
    try:
        data = await asyncio.wait_for(
            runtime.job_status(
                job.job_id,
                workspace_root=root,
                run_id=job.run_id,
                session_id=job.session_id,
                ack=job.status in _TERMINAL and job.notified,
            ),
            timeout=query_timeout,
        )
        if data is None:
            # 已发布终态可能刚被 TTL 清掉；不能因 ack 404 把它降级为 unknown。
            updated = (
                job
                if job.status in _TERMINAL
                else job.model_copy(update={"status": "unknown"})
            )
        else:
            status = data.get("status")
            if status not in {"running", "completed", "failed", "timeout", "unknown"}:
                status = "unknown"
            updated = job.model_copy(
                update={
                    "status": status,
                    "exit_code": data.get("exit_code"),
                    "stderr_tail": str(data.get("stderr_tail") or "")[-800:],
                }
            )
    except Exception:
        logger.warning("background job reconcile failed: job=%s", job.job_id, exc_info=True)
        updated = (
            job
            if job.status in _TERMINAL
            else job.model_copy(update={"status": "unknown"})
        )
    state.observe_job(updated)


async def reconcile_jobs(rt: LoopRuntime, *, wait: bool) -> None:
    """查询一次全部未终态 job；``wait=True`` 时仅等待 running 的有界收口。"""
    state = rt.completion_state
    if state is None or not state.jobs:
        return
    scope = _runtime_scope(rt)
    config = rt.completion_config
    timeout = config.job_query_timeout_seconds
    settle = config.job_settle_seconds if wait else 0.0
    deadline = time.monotonic() + max(0.0, settle)

    while True:
        # 未终态持续查询；已通知的终态只确认 ack；未通知终态保留原文供注入。
        jobs = [
            job for job in state.jobs.values()
            if job.status not in _TERMINAL or job.notified
        ]
        if jobs:
            await asyncio.gather(*(
                _query_one(rt, job, scope, timeout) for job in jobs
            ))
        running = [job for job in state.jobs.values() if job.status == "running"]
        if not wait or not running or time.monotonic() >= deadline:
            return
        await asyncio.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
