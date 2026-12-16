from __future__ import annotations

import asyncio
from types import SimpleNamespace

from prismclaw.engine.execution.control.budget import (
    BudgetConfig,
    BudgetPhase,
    BudgetPolicy,
    BudgetState,
    BudgetStopReason,
)
from prismclaw.engine.execution.loop.terminal import terminate


def test_all_three_budget_dimensions_exhausted_have_one_stop_reason() -> None:
    policy = BudgetPolicy(
        BudgetConfig(max_steps=1, max_tool_calls=1, max_seconds=1.0, soft_seconds=0.5)
    )
    state = BudgetState(
        started_at=100.0,
        steps_spent=99,
        tool_calls_spent=99,
        tool_wrapup_step=-1,
    )

    decision = policy.evaluate(state, phase=BudgetPhase.PREPARE, now=10_000.0)

    assert decision.stop_reason is BudgetStopReason.STEPS


def test_concurrent_terminal_calls_apply_side_effects_once() -> None:
    persisted = []
    blocked = []

    async def _persist(_rt):
        await asyncio.sleep(0)
        persisted.append("snapshot")

    async def _block(_rt, reason):
        await asyncio.sleep(0)
        blocked.append(reason)

    rt = SimpleNamespace(
        tool_loop_state=None,
        completion_kernel=None,
        task_runtime=None,
        terminal_messages={"timeout": "timeout", "budget_seconds": "budget"},
        terminated_by=None,
    )
    state = SimpleNamespace(terminal_error=None)

    import prismclaw.engine.execution.loop.terminal as terminal_module

    original_persist = terminal_module.persist_snapshot_fn
    original_block = terminal_module.mark_task_blocked
    terminal_module.persist_snapshot_fn = _persist
    terminal_module.mark_task_blocked = _block
    try:

        async def _run():
            await asyncio.gather(
                terminate(rt, state, "timeout"),
                terminate(rt, state, "budget_seconds"),
                terminate(rt, state, "budget_iterations"),
            )

        asyncio.run(_run())
    finally:
        terminal_module.persist_snapshot_fn = original_persist
        terminal_module.mark_task_blocked = original_block

    assert len(persisted) == 1
    assert len(blocked) == 1
    assert state.terminal_error is not None
    assert rt.terminated_by.value == state.terminal_error.error_code
