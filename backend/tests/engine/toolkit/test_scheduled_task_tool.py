"""scheduled_task 工具回归：创建/触发链路与 TYPE_CHECKING 类型的运行时解析。

历史故障：``_redis`` / ``_dispatch`` 把仅在 ``TYPE_CHECKING`` 下导入的类型
直接放进 ``cast()`` 首参，``from __future__ import annotations`` 不会延迟
cast 实参求值，create 成功落库后在失效广播阶段抛 NameError。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

from prismclaw.engine.toolkit.misc.scheduled_task import ScheduledTaskTool
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.agent.data_types import TextBlock
from prismclaw.schema.content.content_types import ToolResult
from prismclaw.schema.scheduler import (
    ScheduledTask,
    ScheduledTaskRun,
    SchedulerDispatchJob,
)


class _FakeStore:
    def __init__(self) -> None:
        self.tasks: dict[str, ScheduledTask] = {}
        self.runs: dict[str, ScheduledTaskRun] = {}

    async def count_user_tasks(self, user_id: str) -> int:
        return len(self.tasks)

    async def put_task(self, task: ScheduledTask) -> None:
        self.tasks[task.id] = task

    async def get_task(self, task_id: str) -> ScheduledTask | None:
        return self.tasks.get(task_id)

    async def add_run(
        self, run: ScheduledTaskRun, *, fired_task_id: str, fired_at: float
    ) -> bool:
        self.runs[run.id] = run
        return True

    async def update_run(self, run_id: str, **fields: object) -> None:
        # 触发成功路径不更新 run；失败回写在本回归中无需模拟。
        return None


class _FakeRedis:
    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []

    async def publish(self, channel: str, message: str) -> None:
        self.published.append((channel, message))


class _FakeDispatch:
    def __init__(self) -> None:
        self.enqueued: list[SchedulerDispatchJob] = []

    async def enqueue(self, job: SchedulerDispatchJob) -> None:
        self.enqueued.append(job)


def _context(
    store: _FakeStore,
    redis: _FakeRedis | None = None,
    dispatch: _FakeDispatch | None = None,
) -> ToolContext:
    return ToolContext(
        workspace_id="default",
        workspace_path=Path("/tmp"),
        session_id="s:1",
        user_id="admin",
        scheduler_store=store,
        scheduler_redis_client=redis,
        scheduler_dispatch=dispatch,
    )


def _run(coro: Coroutine[Any, Any, ToolResult]) -> ToolResult:
    return asyncio.run(coro)


def _text(result: ToolResult) -> str:
    block = result.content[0]
    assert isinstance(block, TextBlock)
    return block.text


def _seed_task(store: _FakeStore) -> ScheduledTask:
    task = ScheduledTask(
        user_id="admin",
        workspace_id="default",
        name="每日AI新闻整理",
        instruction="搜索过去24小时AI新闻并结构化输出",
        cron_expr="0 10 * * *",
        schedule_spec={"type": "day", "hour": 10, "minute": 0},
        enabled=True,
        conversation_id="s:1",
        created_at=time.time(),
    )
    store.tasks[task.id] = task
    return task


def test_create_persists_and_publishes_invalidation() -> None:
    store = _FakeStore()
    redis = _FakeRedis()
    ctx = _context(store, redis)
    tool = ScheduledTaskTool()

    # 无派发队列时解析结果应为 None；旧实现在这里就会因 cast 首参抛 NameError。
    assert tool._dispatch(ctx) is None

    result = _run(
        tool.execute(
            {
                "_call_id": "c1",
                "action": "create",
                "name": "每日AI新闻整理",
                "instruction": "搜索过去24小时AI新闻并结构化输出",
                "schedule": {"type": "day", "hour": 10, "minute": 0},
                "enabled": True,
            },
            ctx,
        )
    )

    assert not result.is_error, f"创建不应失败：{_text(result)}"
    assert len(store.tasks) == 1
    task = next(iter(store.tasks.values()))
    assert task.cron_expr == "0 10 * * *"
    assert task.enabled is True
    assert redis.published == [("prismclaw:scheduler:invalidate", task.id)]


def test_create_succeeds_without_redis_client() -> None:
    store = _FakeStore()
    ctx = _context(store)

    result = _run(
        ScheduledTaskTool().execute(
            {
                "_call_id": "c2",
                "action": "create",
                "name": "n",
                "instruction": "do something self-contained",
                "schedule": {"type": "day", "hour": 9, "minute": 30},
            },
            ctx,
        )
    )

    assert not result.is_error, f"无 redis 客户端时应跳过失效广播：{_text(result)}"
    assert len(store.tasks) == 1


def test_trigger_enqueues_dispatch_job() -> None:
    store = _FakeStore()
    task = _seed_task(store)
    dispatch = _FakeDispatch()
    ctx = _context(store, dispatch=dispatch)

    result = _run(
        ScheduledTaskTool().execute(
            {"_call_id": "c3", "action": "trigger", "task_id": task.id},
            ctx,
        )
    )

    assert not result.is_error, f"触发不应失败：{_text(result)}"
    assert len(dispatch.enqueued) == 1
    job = dispatch.enqueued[0]
    assert job.task_id == task.id
    assert job.user_id == "admin"
    assert len(store.runs) == 1
