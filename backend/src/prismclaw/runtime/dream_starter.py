"""Dream dispatch 启动服务 — 从 wiring/bundles/runtime.py 迁出"""

from __future__ import annotations

import logging
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Any, NamedTuple

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from fastapi import FastAPI

    from prismclaw.engine.dream.dispatch.dispatch import (
        DreamDispatchConsumer,
        RedisDreamDispatchQueue,
    )
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
    from prismclaw.schema.services.task_protocol import TaskManagerProtocol


class DreamStartResult(NamedTuple):
    dream_dispatch_consumer: DreamDispatchConsumer | None = None
    dream_dispatch_health_task_id: str | None = None


async def start_dream_dispatch_if_available(
    *,
    app: FastAPI,
    runner_deps: AgentRunnerDeps,
    dream_dispatch_queue: RedisDreamDispatchQueue | None,
    task_manager: TaskManagerProtocol,
    worker_id: str,
    dream_health_loop: Callable[..., Coroutine[Any, Any, None]],
    dream_health_interval_s: float,
) -> DreamStartResult:
    """启动 dream dispatch consumer 和 health loop（如果配置启用且前置条件满足）"""
    from prismclaw.engine.dream.dispatch.dispatch import DreamDispatchConsumer

    dream_dispatch_consumer = None
    dream_dispatch_health_task_id = None

    dream_boundary = runner_deps.dream.boundary
    process_job = getattr(dream_boundary, "run_dispatched_job", None)
    if callable(process_job) and dream_dispatch_queue is not None:
        dream_dispatch_consumer = DreamDispatchConsumer(
            queue=dream_dispatch_queue,
            task_manager=task_manager,
            consumer_name=worker_id,
            process_job=process_job,
            # 回收阈值须远超最长 dream 任务时长（nightly 实测可达小时级）：
            # 任务仅在完成时 ack，阈值过短会把执行中的长任务当闲置消息回收重投。
            # 不再复用 affinity.stale_threshold（90s，语义是判 worker 死亡）。
            reclaim_idle_ms=60 * 60 * 1000,
        )
        task_manager.spawn(
            "dream-dispatch-consumer",
            dream_dispatch_consumer.start(),
            category="dream",
            owner=worker_id,
        )

    dream_ops = getattr(app.state, "dream_ops", None)
    if dream_dispatch_queue is not None and dream_ops is not None:
        dream_dispatch_health_task_id = task_manager.spawn(
            "dream-dispatch-health",
            dream_health_loop(
                dream_ops,
                interval_s=dream_health_interval_s,
            ),
            category="dream",
            owner=worker_id,
        )

    return DreamStartResult(
        dream_dispatch_consumer=dream_dispatch_consumer,
        dream_dispatch_health_task_id=dream_dispatch_health_task_id,
    )
