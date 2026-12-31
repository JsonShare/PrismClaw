from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from prismclaw.engine.execution.loop import runtime as runtime_module
from prismclaw.engine.execution.loop.runtime import LoopRuntime, build_runtime
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext


def _context_with_deadline(remaining_s: float) -> ToolContext:
    return ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        run_deadline_at=time.time() + remaining_s,
    )


def test_dispatch_timeout_is_capped_by_parent_remaining_hard_deadline() -> None:
    from prismclaw.engine.execution.dispatch.execution_entry import (
        _resolve_dispatch_timeout,
    )

    context = _context_with_deadline(30.0)
    tool = SimpleNamespace(timeout_seconds=240.0)

    timeout = _resolve_dispatch_timeout(tool, {}, 240.0, context)

    assert 0 < timeout <= 30.0


def test_subagent_resolver_caps_fork_outer_timeout_by_parent_deadline() -> None:
    from prismclaw.engine.subagent.tool import SubAgentTool

    context = _context_with_deadline(30.0)
    resolver = SubAgentTool.resolve_dispatch_timeout_seconds

    timeout = resolver(SimpleNamespace(), {}, context)

    assert 0 < timeout <= 30.0


def test_fork_budget_uses_parent_remaining_instead_of_unlimited() -> None:
    from prismclaw.engine.subagent.core._context_mixin import ContextMixin

    parent = _context_with_deadline(30.0)
    instance = SimpleNamespace(
        _is_fork=True,
        _parent_ctx=parent,
        _manifest=SimpleNamespace(max_turns=99, timeout_seconds=240.0),
        _settings=SimpleNamespace(default_max_turns=99, default_timeout_seconds=240.0),
    )

    instance._resolve_timeout = lambda: ContextMixin._resolve_timeout(instance)
    budget = ContextMixin._resolve_budget(instance)

    assert budget.max_seconds is not None
    assert 0 < budget.max_seconds <= 30.0
    assert budget.max_steps is None


def test_non_fork_child_without_own_timeout_still_inherits_parent_cap() -> None:
    from prismclaw.engine.subagent.core._context_mixin import ContextMixin

    instance = SimpleNamespace(
        _is_fork=False,
        _parent_ctx=_context_with_deadline(30.0),
        _manifest=SimpleNamespace(max_turns=5, timeout_seconds=0),
        _settings=SimpleNamespace(default_max_turns=5, default_timeout_seconds=0),
    )
    instance._resolve_timeout = lambda: ContextMixin._resolve_timeout(instance)

    budget = ContextMixin._resolve_budget(instance)

    assert budget.max_seconds is not None
    assert 0 < budget.max_seconds <= 30.0
    assert budget.max_steps == 5


def test_hitl_wait_shift_also_moves_derived_child_deadline() -> None:
    from prismclaw.engine.execution.loop.terminal import _deduct_wait_time_from_budget

    started_at = time.time() - 10.0
    loop_state = SimpleNamespace(started_at=started_at)
    tool_ctx = SimpleNamespace(run_deadline_at=started_at + 240.0)
    rt = SimpleNamespace(
        run_state=SimpleNamespace(loop_state=loop_state),
        run_started=started_at,
        tool_ctx=tool_ctx,
        budget_policy=SimpleNamespace(config=SimpleNamespace(max_seconds=240.0)),
    )

    _deduct_wait_time_from_budget(rt, 20.0)

    assert loop_state.started_at == started_at + 20.0
    assert tool_ctx.run_deadline_at == loop_state.started_at + 240.0

    rt.budget_policy.config.max_seconds = None
    _deduct_wait_time_from_budget(rt, 5.0)
    assert tool_ctx.run_deadline_at is None


def test_recovery_keeps_persisted_wall_clock_origin_and_derives_same_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_started_at = time.time() - 100.0
    loop_state = SimpleNamespace(
        started_at=old_started_at,
        steps_spent=2,
        tool_calls_spent=1,
        tool_wrapup_step=-1,
    )
    request = SimpleNamespace(
        session_id="s",
        request_id="run-1",
        recovery_run_id="run-1",
        confirmation_decision=None,
        completion_state=None,
    )
    rt = LoopRuntime(
        deps=SimpleNamespace(
            config=SimpleNamespace(
                control=SimpleNamespace(),
                budget=SimpleNamespace(
                    steps=20,
                    tool_calls=50,
                    hard_s=240,
                    soft_s=180,
                ),
            ),
            persistence=SimpleNamespace(run_snapshot_store=None),
            session_store=None,
        ),
        request=request,
        run_state=SimpleNamespace(loop_state=loop_state),
        snapshot=SimpleNamespace(),
        initial_task_spec=SimpleNamespace(task_id="task-1"),
        run_started=time.time(),
        run_deadline_s=240.0,
        tool_ctx=SimpleNamespace(run_deadline_at=None),
        tool_workspace_path=Path("/tmp"),
        pipeline=object(),
        tool_loop_state=object(),
        task_runtime=None,
    )

    monkeypatch.setattr(
        runtime_module,
        "_restore_completion_state",
        lambda *_args, **_kwargs: SimpleNamespace(task_id="task-1"),
    )

    class _Kernel:
        def __init__(self, **kwargs: object) -> None:
            self.finalize_injected = False
            self.reviewer = kwargs.get("reviewer")

    from prismclaw.engine.execution.control import kernel as kernel_module

    monkeypatch.setattr(kernel_module, "CompletionKernel", _Kernel)

    built = build_runtime(rt)

    assert built.run_started == old_started_at
    assert loop_state.started_at == old_started_at
    assert built.tool_ctx.run_deadline_at == pytest.approx(old_started_at + 240.0)


def test_build_runtime_backfills_completion_state_into_existing_tool_ctx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回归：RunPreparer 先于 build_runtime 构造 ToolContext，state 初始为 None；
    build_runtime 重建完成状态后必须回写，工具追加完成义务才能拿到 state。"""

    tool_ctx = ToolContext(workspace_id="w", workspace_path=Path("/tmp"))
    assert tool_ctx.completion_state is None
    assert tool_ctx.completion_reviewer is None

    request = SimpleNamespace(
        session_id="s",
        request_id="run-1",
        recovery_run_id=None,
        confirmation_decision=None,
        completion_state=None,
    )
    rt = LoopRuntime(
        deps=SimpleNamespace(
            config=SimpleNamespace(
                control=SimpleNamespace(),
                budget=SimpleNamespace(steps=20, tool_calls=50, hard_s=240, soft_s=180),
            ),
            persistence=SimpleNamespace(run_snapshot_store=None),
            session_store=None,
        ),
        request=request,
        run_state=SimpleNamespace(loop_state=SimpleNamespace(started_at=time.time())),
        snapshot=SimpleNamespace(),
        initial_task_spec=SimpleNamespace(task_id="task-1"),
        run_started=time.time(),
        run_deadline_s=240.0,
        tool_ctx=tool_ctx,
        tool_workspace_path=Path("/tmp"),
        pipeline=object(),
        tool_loop_state=object(),
        task_runtime=None,
    )

    sentinel_state = SimpleNamespace(task_id="task-1")
    monkeypatch.setattr(
        runtime_module,
        "_restore_completion_state",
        lambda *_args, **_kwargs: sentinel_state,
    )

    captured: dict[str, object] = {}

    class _Kernel:
        def __init__(self, **kwargs: object) -> None:
            captured["state"] = kwargs.get("state")
            self.reviewer = kwargs.get("reviewer")

    from prismclaw.engine.execution.control import kernel as kernel_module

    monkeypatch.setattr(kernel_module, "CompletionKernel", _Kernel)

    build_runtime(rt)

    assert tool_ctx.completion_state is sentinel_state
    assert captured["state"] is sentinel_state
    assert tool_ctx.completion_reviewer is not None
    assert tool_ctx.completion_reviewer is rt.completion_kernel.reviewer
