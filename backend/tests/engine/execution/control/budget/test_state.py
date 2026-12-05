"""BudgetState：LoopState 的只读投影。"""

from __future__ import annotations

from dataclasses import dataclass

from prismclaw.engine.execution.control.budget import BudgetState


@dataclass
class _LoopStateStub:
    """LoopState 的结构子集；真实模型的字段在 S2 接入后由集成测试覆盖。"""

    started_at: float = 0.0
    steps_spent: int = 0
    tool_calls_spent: int = 0
    tool_wrapup_step: int = -1


def test_of_projects_all_fields() -> None:
    loop_state = _LoopStateStub(
        started_at=1234.5,
        steps_spent=7,
        tool_calls_spent=11,
        tool_wrapup_step=8,
    )
    state = BudgetState.of(loop_state)
    assert state.started_at == 1234.5
    assert state.steps_spent == 7
    assert state.tool_calls_spent == 11
    assert state.tool_wrapup_step == 8


def test_of_defaults_for_fresh_loop_state() -> None:
    state = BudgetState.of(_LoopStateStub())
    assert state.started_at == 0.0
    assert state.steps_spent == 0
    assert state.tool_calls_spent == 0
    assert state.tool_wrapup_step == -1


def test_projection_is_a_snapshot() -> None:
    loop_state = _LoopStateStub(steps_spent=1)
    state = BudgetState.of(loop_state)
    loop_state.steps_spent = 2
    assert state.steps_spent == 1
