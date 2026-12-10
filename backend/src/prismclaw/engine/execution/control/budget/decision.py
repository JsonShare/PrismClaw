"""预算裁决的纯输出类型。

``BudgetDecision`` 只描述「资源还剩多少、是否必须收尾」，不携带命令、
不产生副作用；宿主持有它决定终止、冻结工具或注入指令。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class BudgetStopReason(StrEnum):
    """终止维度。宿主按此映射终态标签，不再自己判断是哪种资源耗尽。"""

    STEPS = "steps"
    TOOL_CALLS = "tool_calls"
    HARD_SECONDS = "hard_seconds"


class BudgetSignal(StrEnum):
    """需要向模型披露的 advisory 信号。

    只承载「接近上限、需收敛」这一条；「最后一轮」由 ``last_turn`` 表达，
    不重复编码为信号。
    """

    RUN_BUDGET_NEAR_LIMIT = "run_budget_near_limit"


class BudgetPhase(StrEnum):
    """求值相位。同一策略在不同相位看到的消耗量不同（stream 已自增步数）。"""

    PREPARE = "prepare"
    STREAM = "stream"
    DECIDE = "decide"


@dataclass(frozen=True, slots=True)
class BudgetDecision:
    stop_reason: BudgetStopReason | None = None
    wrapping: bool = False
    last_turn: bool = False
    signals: tuple[BudgetSignal, ...] = ()
    per_call_cap_s: float | None = None
    wrapup_step_to_set: int | None = None
    tools_left: int | None = None

    @property
    def should_stop(self) -> bool:
        return self.stop_reason is not None

    @property
    def freeze_tools(self) -> bool:
        return self.wrapping or self.last_turn
