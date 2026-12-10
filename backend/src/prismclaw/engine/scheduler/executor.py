"""Scheduled execution — a cron trigger for an ordinary chat turn.

定时只是「触发方式」，不是另一套执行 mode。本模块只负责调度状态机：
run 状态记录、状态通知、连续失败熔断。触发幂等由 store 的确定性 run.id
提供，本层不再判重、不设跨 worker 执行锁、不猜测执行时长。

实际执行完全复用 app/web/chat/chat_runner._run_chat → run_agent_stream
主链路（由 app 层通过 run_chat 回调注入，engine 层不反向依赖 app/web）：
- 事件走同一套 WS 协议。虚拟 socket 复用主链路的 fanout 投递到该用户的
  活跃连接 —— 用户打开会话就实时显示，没打开就静默；「没有界面」不算
  发送失败，不会触发 WS 故障重试。
- 消息 / 执行时间线 / 交付物元数据由主链路统一落库，因此刷新后仍能看到
  完整的「任务描述 → 执行过程 → 执行结果 → 交付物」。
- 调度层不设执行超时：普通 chat 能跑多久，定时任务就能跑多久。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from prismclaw.engine.experts.codes import ExpertError
from prismclaw.engine.experts.selection import select_session_expert
from prismclaw.schema.scheduler.scheduler import SchedulerDispatchJob
from prismclaw.schema.scheduler.scheduler import SchedulerStoreProtocol as SchedulerStore
from prismclaw.schema.session.ids import build_web_session_key

if TYPE_CHECKING:
    from fastapi import FastAPI

    from prismclaw.infra.settings import SchedulerSettings

logger = logging.getLogger(__name__)

# app 层注入：async (*, user_id, conversation_id, content, workspace_id) -> None
RunChatFn = Callable[..., Awaitable[None]]
# 跨 worker 广播：async (user_id, event_type, data) -> None
BroadcastFn = Callable[[str, str, dict[str, Any]], Awaitable[None]]


class ScheduledRunExecutor:
    """Runs one already-claimed fire as an ordinary chat turn.

    Trigger idempotency, dispatch and crash semantics are owned by the
    store/queue; this class only records the run's state and result.
    """

    def __init__(
        self,
        *,
        app: FastAPI,
        store: SchedulerStore,
        settings: SchedulerSettings,
        broadcast: BroadcastFn | None = None,
        run_chat: RunChatFn | None = None,
    ) -> None:
        self._app = app
        self._store = store
        self._settings = settings
        self._broadcast = broadcast
        self._run_chat = run_chat

    async def execute(self, job: SchedulerDispatchJob) -> None:
        """Run one already-claimed fire.

        ``store.add_run`` (deterministic run id + ON CONFLICT DO NOTHING)
        and single-delivery dispatch already guarantee uniqueness, so this
        layer neither re-checks prior runs nor takes an execution lock.
        """
        await self._execute_inner(job)

    async def _execute_inner(self, job: SchedulerDispatchJob) -> None:
        """Core scheduling state machine: statuses, notifications, breaker."""
        started_at = time.time()
        await self._store.update_run(job.run_id, status="running", started_at=started_at)
        await self._store.update_status(job.task_id, "running")
        await self._notify(
            job.user_id,
            "scheduled_task.started",
            {
                "task_id": job.task_id,
                "run_id": job.run_id,
            },
        )

        session_id: str | None = None
        error: str | None = None
        status = "success"

        try:
            session_id = await self._create_session(job)
            if self._run_chat is None:
                raise RuntimeError("run_chat not injected; scheduler cannot execute")
            # 与普通 chat.send 完全同一条执行链路；conversation_id 直接用
            # 已创建的 session_id，_run_chat 会复用这个会话（web: 前缀）。
            # 调度层不套执行超时：普通 chat 能跑多久，定时任务就能跑多久。
            await self._run_chat(
                user_id=job.user_id,
                conversation_id=session_id,
                content=job.instruction,
                workspace_id=job.workspace_id or "default",
            )
        except Exception as exc:
            status = "failed"
            error = str(exc)[:500]
            logger.exception(
                "scheduler.execute.error",
                extra={"run_id": job.run_id, "task_id": job.task_id},
            )

        finished_at = time.time()
        duration = finished_at - started_at

        await self._store.update_run(
            job.run_id,
            status=status,
            finished_at=finished_at,
            session_id=session_id,
            error=error,
            duration_s=round(duration, 2),
        )
        if session_id:
            await self._store.set_conversation(job.task_id, session_id)

        # Failure tracking + circuit breaker
        if status == "failed":
            task = await self._store.get_task(job.task_id)
            if task:
                failures = task.consecutive_failures + 1
                if failures >= self._settings.max_consecutive_failures:
                    await self._store.update_status(
                        job.task_id,
                        "disabled",
                        consecutive_failures=failures,
                    )
                    # Also disable in the persisted task
                    task.enabled = False
                    await self._store.put_task(task)
                    await self._notify(
                        job.user_id,
                        "scheduled_task.disabled",
                        {
                            "task_id": job.task_id,
                            "reason": f"{failures} consecutive failures",
                        },
                    )
                    logger.warning(
                        "scheduler.task.circuit_break",
                        extra={"task_id": job.task_id, "failures": failures},
                    )
                else:
                    await self._store.update_status(
                        job.task_id,
                        status,
                        consecutive_failures=failures,
                    )
        else:
            await self._store.update_status(job.task_id, "success", consecutive_failures=0)

        await self._notify(
            job.user_id,
            "scheduled_task.completed",
            {
                "task_id": job.task_id,
                "run_id": job.run_id,
                "status": status,
                "session_id": session_id,
                "duration_s": round(duration, 2),
                "error": error,
            },
        )

    # ── Internal ───────────────────────────────────────────────────────

    async def _create_session(self, job: SchedulerDispatchJob) -> str:
        """Create the session this run writes into (title = task name)."""
        session_store = self._app.state.runner_deps.session_store
        if session_store is None:
            raise RuntimeError("session_store not available; cannot create execution session")
        wid = job.workspace_id or "default"
        session_key = build_web_session_key(job.user_id, wid)
        created = await session_store.create_new_session(
            session_key=session_key,
            workspace_id=wid,
            agent_id="default",
            title=job.task_name,
        )
        session_id = str(created.header.id)
        await self._bind_expert(job, session_id)
        return session_id

    async def _bind_expert(self, job: SchedulerDispatchJob, session_id: str) -> None:
        """在 run_chat 之前把任务绑定的专家写入 session header。

        执行作用域从 ``header.expert_id`` 推导，这里是唯一注入点。专家下架 /
        策略禁用时降级为普通 chat，不让定时任务失败；运行时尚未装配依赖同理。
        其余异常（例如绑定实现自身的 bug）照常抛出，不伪装成失效。
        """
        expert_id = job.expert_id
        if not expert_id:
            return

        def skipped(reason: str) -> None:
            logger.info(
                "scheduled_task.expert_skipped",
                extra={
                    "run_id": job.run_id,
                    "task_id": job.task_id,
                    "session_id": session_id,
                    "expert_id": expert_id,
                    "reason": reason,
                },
            )

        web_deps = getattr(self._app.state, "web_deps", None)
        expert = getattr(getattr(web_deps, "runner_deps", None), "expert", None)
        builtin = getattr(expert, "expert_registry", None)
        states = getattr(expert, "capability_policy_registry", None)
        # session_store 属于 app.state.runner_deps，与 web_deps.runner_deps 是两个对象
        session_store = getattr(getattr(self._app.state, "runner_deps", None), "session_store", None)
        if not (builtin and states and session_store):
            skipped("runtime_not_ready")
            return

        try:
            await select_session_expert(
                session_id,
                expert_id,
                session_store=session_store,
                expert_registry=builtin,
                capability_policy_registry=states,
            )
        except ExpertError as exc:
            skipped(exc.code.value)

    async def _notify(self, user_id: str, event_type: str, data: dict[str, Any]) -> None:
        if self._broadcast:
            try:
                await self._broadcast(user_id, event_type, data)
            except Exception:
                logger.debug("scheduler.notify.failed", extra={"event": event_type})
