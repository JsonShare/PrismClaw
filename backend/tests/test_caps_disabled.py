"""预算上限禁用回归。

* ``BudgetPolicy`` 在未设上限（``max_steps=None``）时任何步数都不终止；
  设上限时按剩余量判定，收尾轮语义由 ``test_policy`` 覆盖。
* 预算上限统一由 ``agent.budget`` 表达；``hard_s<=0`` 归一为无时间上限，
  此时 ``run_deadline_s=0``、``BudgetConfig.max_seconds=None``，时间维度整体不参与。
* agent.yaml 实际配置为正数（防配置回退）。
"""

from __future__ import annotations

import time
from pathlib import Path

from prismclaw.engine.execution.checkpoint.models import LoopState
from prismclaw.engine.execution.control.budget import (
    BudgetConfig,
    BudgetPhase,
    BudgetPolicy,
    BudgetState,
    BudgetStopReason,
)
from prismclaw.engine.execution.control.kernel import TerminalReason, budget_terminal_reason
from prismclaw.engine.foundation.runtime_util import remaining_run_seconds
from prismclaw.infra.config_io import load_document

_AGENT_CONFIG = Path(__file__).resolve().parents[1] / "configs" / "agent.yaml"


def _policy(max_steps: int | None) -> BudgetPolicy:
    return BudgetPolicy(BudgetConfig(max_steps=max_steps))


def test_budget_unlimited_never_fires():
    policy = _policy(None)
    for steps in (0, 1, 150, 9999):
        decision = policy.evaluate(
            BudgetState.of(LoopState(steps_spent=steps)),
            phase=BudgetPhase.PREPARE,
            now=time.monotonic(),
        )
        assert decision.should_stop is False, f"unlimited wrongly stopped at steps={steps}"


def test_budget_positive_max_steps_still_fires():
    policy = _policy(5)
    assert (
        policy.evaluate(
            BudgetState.of(LoopState(steps_spent=4)),
            phase=BudgetPhase.PREPARE,
            now=time.monotonic(),
        ).should_stop
        is False
    )
    decision = policy.evaluate(
        BudgetState.of(LoopState(steps_spent=5)),
        phase=BudgetPhase.PREPARE,
        now=time.monotonic(),
    )
    assert decision.should_stop is True
    assert budget_terminal_reason(decision.stop_reason) is TerminalReason.BUDGET_ITERATIONS


def test_budget_stop_reason_maps_to_terminal_label():
    """三种预算耗尽维度各映射到独立终态码，不复用 budget_iterations。"""
    assert budget_terminal_reason(BudgetStopReason.STEPS) is TerminalReason.BUDGET_ITERATIONS
    assert budget_terminal_reason(BudgetStopReason.TOOL_CALLS) is TerminalReason.BUDGET_TOOL_CALLS
    assert budget_terminal_reason(BudgetStopReason.HARD_SECONDS) is TerminalReason.BUDGET_SECONDS


def test_remaining_run_seconds_zero_disables():
    assert remaining_run_seconds(0.0, 0.0) is None
    # 正 deadline 仍返回剩余值（能力保留）
    started = time.monotonic()
    assert remaining_run_seconds(3600.0, started) > 3500


def test_stream_timeout_wire_codes_map_to_distinct_terminal_labels():
    """流内超时按来源落不同终态：预算墙钟 → budget_seconds；provider/idle → timeout。

    防止「provider 超时被误报为预算耗尽」，也防止「任何超时都停在 DONE」。
    """
    from prismclaw.engine.execution.loop.stream import _TIMEOUT_TERMINAL_BY_WIRE_CODE

    assert _TIMEOUT_TERMINAL_BY_WIRE_CODE["budget_timeout"] == "budget_seconds"
    assert _TIMEOUT_TERMINAL_BY_WIRE_CODE["timeout"] == "timeout"
    assert set(_TIMEOUT_TERMINAL_BY_WIRE_CODE) == {"budget_timeout", "timeout"}


def test_agent_config_budget_present():
    """预算上限已由单一 agent.budget 取代 max_iterations/run_seconds。"""
    cfg = load_document(_AGENT_CONFIG)
    agent = cfg["agent"]
    assert "max_iterations" not in agent, "max_iterations 已由 agent.budget 取代"
    assert "run_seconds" not in agent["timeouts"], "run_seconds 已由 agent.budget.hard_s 取代"
    budget = agent["budget"]
    assert budget["steps"] > 0
    assert budget["tool_calls"] > 0
    assert budget["hard_s"] > 0
    assert budget["soft_s"] <= budget["hard_s"]
