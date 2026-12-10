"""BudgetPolicy golden matrix。

期望值全部手写，不复用旧实现；每一项都可回推到 Spec §4.4 的公式。
``T`` 是 run 起点（单调时钟），``now`` 显式传入，策略不读时钟。
"""

from __future__ import annotations

import pytest

from prismclaw.engine.execution.control.budget import (
    BudgetConfig,
    BudgetDecision,
    BudgetPhase,
    BudgetPolicy,
    BudgetSignal,
    BudgetState,
    BudgetStopReason,
)

T = 1000.0


def _policy(
    *,
    steps: int | None = None,
    tools: int | None = None,
    hard: float | None = None,
    soft: float | None = None,
) -> BudgetPolicy:
    return BudgetPolicy(
        BudgetConfig(
            max_steps=steps,
            max_tool_calls=tools,
            max_seconds=hard,
            soft_seconds=soft,
        )
    )


def _state(
    *,
    steps_spent: int = 0,
    tools_spent: int = 0,
    wrapup: int = -1,
    started_at: float = T,
) -> BudgetState:
    return BudgetState(
        started_at=started_at,
        steps_spent=steps_spent,
        tool_calls_spent=tools_spent,
        tool_wrapup_step=wrapup,
    )


# ── 未配置 ──


def test_unlimited_returns_empty_decision() -> None:
    decision = BudgetPolicy(BudgetConfig.unlimited()).evaluate(
        _state(steps_spent=999), phase=BudgetPhase.STREAM, now=T + 10_000
    )
    assert decision == BudgetDecision()
    assert decision.should_stop is False
    assert decision.last_turn is False
    assert decision.signals == ()
    assert decision.per_call_cap_s is None


def test_started_at_zero_is_treated_as_now() -> None:
    decision = _policy(steps=10, hard=600).evaluate(
        _state(started_at=0.0), phase=BudgetPhase.PREPARE, now=T
    )
    assert decision.should_stop is False
    # origin 取 now → 剩余 600s，非最后一轮，cap 扣 reserve 后仍取上限
    assert decision.last_turn is False
    assert decision.per_call_cap_s == 240.0


# ── 步数 ──


def test_single_step_last_turn_then_stop() -> None:
    policy = _policy(steps=1)
    prepare = policy.evaluate(_state(), phase=BudgetPhase.PREPARE, now=T)
    assert prepare.should_stop is False
    assert prepare.last_turn is True
    # 最后一轮不再发 advisory 信号（由 last_turn 表达）
    assert prepare.signals == ()

    # stream 入口已自增步数：turns_left 归零
    stream = policy.evaluate(_state(steps_spent=1), phase=BudgetPhase.STREAM, now=T)
    assert stream.stop_reason is BudgetStopReason.STEPS
    assert stream.last_turn is True
    assert stream.signals == ()


def test_near_limit_emits_advisory_only_before_last_turn() -> None:
    decision = _policy(steps=20).evaluate(_state(steps_spent=18), phase=BudgetPhase.STREAM, now=T)
    assert decision.should_stop is False
    assert decision.last_turn is False
    assert decision.wrapping is True  # turns_left == 2
    assert decision.signals == (BudgetSignal.RUN_BUDGET_NEAR_LIMIT,)


def test_tool_budget_convergence_emits_remaining_calls_without_step_warning() -> None:
    decision = _policy(steps=50, tools=24).evaluate(
        _state(steps_spent=1, tools_spent=16), phase=BudgetPhase.STREAM, now=T
    )
    assert decision.tools_left == 8
    assert decision.last_turn is False
    assert decision.signals == (BudgetSignal.RUN_BUDGET_NEAR_LIMIT,)


def test_last_turn_suppresses_near_limit_signal() -> None:
    decision = _policy(steps=20).evaluate(_state(steps_spent=19), phase=BudgetPhase.STREAM, now=T)
    assert decision.last_turn is True
    assert decision.signals == ()


def test_steps_exhausted_at_prepare_stops() -> None:
    decision = _policy(steps=10).evaluate(_state(steps_spent=10), phase=BudgetPhase.PREPARE, now=T)
    assert decision.stop_reason is BudgetStopReason.STEPS


# ── 工具预算与收尾轮 ──


def test_tool_budget_exhausted_schedules_wrapup_turn() -> None:
    decision = _policy(steps=10, tools=4, hard=600).evaluate(
        _state(steps_spent=3, tools_spent=4), phase=BudgetPhase.PREPARE, now=T
    )
    assert decision.should_stop is False
    assert decision.wrapup_step_to_set == 4
    assert decision.last_turn is True
    assert decision.wrapping is True


def test_wrapup_turn_survives_stream_phase() -> None:
    decision = _policy(steps=10, tools=4, hard=600).evaluate(
        _state(steps_spent=4, tools_spent=4, wrapup=4), phase=BudgetPhase.STREAM, now=T
    )
    assert decision.should_stop is False
    assert decision.last_turn is True
    assert decision.wrapup_step_to_set is None  # 只有 PREPARE 能安排


def test_stop_after_wrapup_turn_finished() -> None:
    decision = _policy(steps=10, tools=4, hard=600).evaluate(
        _state(steps_spent=4, tools_spent=4, wrapup=4), phase=BudgetPhase.PREPARE, now=T
    )
    assert decision.stop_reason is BudgetStopReason.TOOL_CALLS
    assert decision.wrapup_step_to_set is None


def test_no_wrapup_when_steps_exhausted() -> None:
    decision = _policy(steps=4, tools=4, hard=600).evaluate(
        _state(steps_spent=4, tools_spent=4), phase=BudgetPhase.PREPARE, now=T
    )
    assert decision.stop_reason is BudgetStopReason.STEPS
    assert decision.wrapup_step_to_set is None


def test_no_wrapup_when_hard_deadline_passed() -> None:
    decision = _policy(steps=10, tools=4, hard=600).evaluate(
        _state(steps_spent=3, tools_spent=4), phase=BudgetPhase.PREPARE, now=T + 700
    )
    assert decision.stop_reason is BudgetStopReason.HARD_SECONDS
    assert decision.wrapup_step_to_set is None


def test_decide_never_preempts_wrapup_turn() -> None:
    """工具刚耗尽时必须留给下一轮 prepare 安排收尾轮，不能在 decide 直接终止。"""
    decision = _policy(steps=10, tools=4, hard=600).evaluate(
        _state(steps_spent=3, tools_spent=9), phase=BudgetPhase.DECIDE, now=T
    )
    assert decision.should_stop is False
    assert decision.wrapup_step_to_set is None


def test_decide_still_reports_hard_limits() -> None:
    policy = _policy(steps=10, hard=600)
    assert (
        policy.evaluate(_state(steps_spent=10), phase=BudgetPhase.DECIDE, now=T).stop_reason
        is BudgetStopReason.STEPS
    )
    assert (
        policy.evaluate(_state(steps_spent=1), phase=BudgetPhase.DECIDE, now=T + 600).stop_reason
        is BudgetStopReason.HARD_SECONDS
    )


# ── 时间 ──


def test_soft_deadline_only_wraps() -> None:
    decision = _policy(steps=10, tools=24, hard=600, soft=300).evaluate(
        _state(), phase=BudgetPhase.PREPARE, now=T + 350
    )
    assert decision.should_stop is False
    assert decision.wrapping is True
    assert decision.last_turn is False
    # 剩余 250s：非最后一轮，cap = min(240, 250-120) = 130
    assert decision.per_call_cap_s == 130.0


def test_hard_deadline_stops() -> None:
    decision = _policy(steps=10, hard=600).evaluate(_state(), phase=BudgetPhase.STREAM, now=T + 600)
    assert decision.stop_reason is BudgetStopReason.HARD_SECONDS
    assert decision.last_turn is True


def test_per_call_cap_reserves_tail_time() -> None:
    policy = _policy(steps=10, hard=600)
    # 非最后一轮：cap 取 min(240, remaining - reserve)
    normal = policy.evaluate(_state(), phase=BudgetPhase.STREAM, now=T + 100)
    assert normal.per_call_cap_s == 240.0
    # 最后一轮：不再扣 reserve，直接吃掉剩余
    final = policy.evaluate(_state(), phase=BudgetPhase.STREAM, now=T + 500)
    assert final.last_turn is True
    assert final.per_call_cap_s == 100.0


def test_no_per_call_cap_without_wall_clock() -> None:
    decision = _policy(steps=10, tools=24).evaluate(_state(), phase=BudgetPhase.STREAM, now=T)
    assert decision.per_call_cap_s is None
    # 无墙钟上限时时间维度整体不参与：不会因时间进入最后一轮
    assert decision.last_turn is False


# ── 相位与冻结 ──


@pytest.mark.parametrize("phase", [BudgetPhase.PREPARE, BudgetPhase.STREAM, BudgetPhase.DECIDE])
def test_converging_freezes_tools_without_stopping(phase: BudgetPhase) -> None:
    decision = _policy(steps=10, tools=24, hard=600).evaluate(
        _state(steps_spent=2, tools_spent=16), phase=phase, now=T
    )
    assert decision.should_stop is False
    assert decision.wrapping is True
    assert decision.freeze_tools is True
