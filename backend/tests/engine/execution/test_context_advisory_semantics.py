"""``_context_advisory`` 的占用率必须与 ``evaluate_soft_budget`` 是同一个量。

契约（``_soft_budget.evaluate_soft_budget`` docstring）：
``token_usage / effective_window`` 越过 ``SOFT_BUDGET_WARNING_RATIO`` → warn。

- 分子 = **整轮 prompt** token（历史段实测 + 实测壳长 + 工具 schema 线上开销）
- 分母 = ``effective_window``（毛窗口 − 输出预留）

历史回归：这里曾用"历史段 / h"套同一组阈值，那是一个不同的比例——分母换成
h（≈ ew − 壳 − 动态 − 工具）后，同一组数字会被算成 103% 并直接判 terminate，
而另一条 soft-budget 路径（``history_compaction.try_compaction``）算的是 92%。
阈值一符两义，指标与警告文案都不可比。
"""

from __future__ import annotations

from types import SimpleNamespace

from prismclaw.engine.compression._soft_budget import (
    evaluate_soft_budget,
    render_budget_warning,
)
from prismclaw.engine.compression.zone_budget import (
    ResolvedBudget,
    complete,
    resolve,
)
from prismclaw.engine.context.context_constants import (
    SOFT_BUDGET_TERMINATE_RATIO,
    SOFT_BUDGET_WARNING_RATIO,
)
from prismclaw.engine.execution.loop.stream import _context_advisory
from prismclaw.engine.execution.query.pre_request_pipeline import PreparedTurn
from prismclaw.schema.config.config import CompactionSafetyConfig

_WINDOW = 131_072
_MAX_OUTPUT = 16_384
_TOOLS_WIRE = 1_200
# 段级 cap 后的实测壳长（context_preparation 里 = min(s_budget, 实测冻结段)）。
_MEASURED_SHELL = 1_800


def _budget() -> ResolvedBudget:
    """生产形态：resolve 后用实测壳长 complete 收口。"""
    return complete(
        resolve(window=_WINDOW, max_output=_MAX_OUTPUT, tools_wire=_TOOLS_WIRE),
        shell=_MEASURED_SHELL,
    )


def _safety() -> CompactionSafetyConfig:
    return CompactionSafetyConfig()


def _rt(safety: CompactionSafetyConfig) -> SimpleNamespace:
    """``_context_advisory`` 只读 ``rt.deps.config.context.compaction.safety``。"""
    return SimpleNamespace(
        deps=SimpleNamespace(
            config=SimpleNamespace(
                context=SimpleNamespace(compaction=SimpleNamespace(safety=safety))
            )
        )
    )


def _state(budget: ResolvedBudget, history_tokens: int) -> SimpleNamespace:
    """真 ``PreparedTurn``：``history_budget`` 是派生自预算对象的 @property，
    SimpleNamespace 桩模拟不出来（只会固化一个假契约）。``preflight`` 只有
    ``history_tokens`` 参与判定，用 SimpleNamespace 足够。"""
    prepared = PreparedTurn(
        tools_for_llm=None,
        callable_tools=(),
        turn_state_delta=None,
        audit_trail=[],
        query_loop_state=None,
        prompt_inputs=None,
        resolved_budget=budget,
        preflight=SimpleNamespace(history_tokens=history_tokens),
    )
    return SimpleNamespace(prepared_turn=prepared)


def _history_tokens_for(budget: ResolvedBudget, ratio: float) -> tuple[int, int]:
    """返回 (整轮 prompt token, 对应的历史段实测 token)。"""
    token_usage = int(budget.effective_window * ratio)
    return token_usage, token_usage - budget.shell - budget.tools_wire


def test_ratio_is_whole_window_occupancy() -> None:
    budget = _budget()
    safety = _safety()

    # 整窗占用率 = 92%，落在 [warning 0.90, terminate 0.95) 内。
    token_usage, history_tokens = _history_tokens_for(budget, 0.92)
    advisory = _context_advisory(_rt(safety), _state(budget, history_tokens))

    assert advisory is not None
    expected = evaluate_soft_budget(token_usage, budget.effective_window)
    assert expected.action == "warn"
    # 同一组数字：文案必须与 evaluate_soft_budget 的 verdict 逐字一致，
    # 即百分比 = 整窗占用率。
    assert advisory == render_budget_warning(expected)
    assert f"{token_usage / budget.effective_window:.0%}" in advisory

    # 反证旧口径：用历史段 / h 会算出越过 terminate 阈值的比例。
    assert history_tokens / budget.history >= SOFT_BUDGET_TERMINATE_RATIO


def test_below_warning_ratio_returns_none() -> None:
    budget = _budget()
    safety = _safety()

    token_usage, history_tokens = _history_tokens_for(budget, 0.50)
    assert token_usage / budget.effective_window < SOFT_BUDGET_WARNING_RATIO

    assert _context_advisory(_rt(safety), _state(budget, history_tokens)) is None


def test_kill_switch_off_returns_none() -> None:
    budget = _budget()
    safety = CompactionSafetyConfig(enable_soft_budget=False)

    _, history_tokens = _history_tokens_for(budget, 0.92)

    assert _context_advisory(_rt(safety), _state(budget, history_tokens)) is None
