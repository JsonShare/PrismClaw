"""预算策略：run 资源判定的唯一实现。

纯函数：不读时钟、不写状态、不产生事件。宿主注入 ``now`` 与消耗量快照，
拿回一个决策。

两处容易改错的语义：

* ``steps_spent`` 在 stream 入口自增，因此 prepare 看到的是「上一轮结束后」
  的值，stream / decide 看到的是「本轮已计入」的值。收尾轮与最后一轮判定
  依赖这个相位差，不能抹平。
* 工具预算耗尽不在 decide 相位终止：必须先经过一次纯文本收尾轮，
  而收尾轮只能由 prepare 安排。在 decide 直接终止会让模型手中那批工具结果
  凭空消失。
"""

from __future__ import annotations

from dataclasses import dataclass

from prismclaw.engine.execution.control.budget.config import BudgetConfig
from prismclaw.engine.execution.control.budget.decision import (
    BudgetDecision,
    BudgetPhase,
    BudgetSignal,
    BudgetStopReason,
)
from prismclaw.engine.execution.control.budget.state import BudgetState

#: 「接近上限」的披露阈值。只影响文案信号，不影响终止。
_NEAR_LIMIT_FRACTION = 0.9


@dataclass(frozen=True, slots=True)
class BudgetPolicy:
    config: BudgetConfig

    def evaluate(
        self,
        state: BudgetState,
        *,
        phase: BudgetPhase,
        now: float,
    ) -> BudgetDecision:
        config = self.config
        if config.is_unlimited:
            return BudgetDecision()

        turns_left = None if config.max_steps is None else config.max_steps - state.steps_spent
        tools_left = (
            None
            if config.max_tool_calls is None
            else config.max_tool_calls - state.tool_calls_spent
        )
        # 未初始化或旧版 monotonic 小值不能与当前 epoch/monotonic now 混算。
        from prismclaw.engine.execution.control.budget.deadline import is_epoch_origin

        if is_epoch_origin(now):
            origin = state.started_at if is_epoch_origin(state.started_at) else now
        else:
            origin = (
                state.started_at
                if state.started_at > 0 and not is_epoch_origin(state.started_at)
                else now
            )
        remaining_hard = None if config.max_seconds is None else (origin + config.max_seconds) - now
        remaining_soft = (
            None if config.soft_seconds is None else (origin + config.soft_seconds) - now
        )

        wrapup_step = state.tool_wrapup_step
        wrapup_target = state.steps_spent + 1 if phase is BudgetPhase.PREPARE else state.steps_spent
        wrapup_turn = False
        wrapup_step_to_set: int | None = None
        if (
            tools_left is not None
            and tools_left <= 0
            and (turns_left is None or turns_left > 0)
            and (remaining_hard is None or remaining_hard > config.reserve_seconds)
        ):
            if phase is BudgetPhase.PREPARE and wrapup_step < 0:
                wrapup_step = wrapup_target
                wrapup_step_to_set = wrapup_target
            wrapup_turn = wrapup_step == wrapup_target

        wrapping = (
            (turns_left is not None and turns_left <= 2)
            or (remaining_soft is not None and remaining_soft <= 0)
            or (tools_left is not None and tools_left <= config.converge_tools)
        )
        last_turn = (
            (turns_left is not None and turns_left <= 1)
            or (remaining_hard is not None and remaining_hard <= config.reserve_seconds)
            or wrapup_turn
        )

        stop_reason = self._stop_reason(
            phase=phase,
            turns_left=turns_left,
            tools_left=tools_left,
            remaining_hard=remaining_hard,
            wrapup_turn=wrapup_turn,
        )

        signals: list[BudgetSignal] = []
        steps_near_limit = (
            config.max_steps is not None
            and state.steps_spent >= _NEAR_LIMIT_FRACTION * config.max_steps
        )
        tools_near_limit = (
            tools_left is not None and tools_left <= config.converge_tools
        )
        if not last_turn and (steps_near_limit or tools_near_limit):
            signals.append(BudgetSignal.RUN_BUDGET_NEAR_LIMIT)

        per_call_cap_s: float | None = None
        if remaining_hard is not None:
            cap = config.per_call_cap
            budget_for_call = (
                remaining_hard if last_turn else remaining_hard - config.reserve_seconds
            )
            per_call_cap_s = min(cap, max(0.0, budget_for_call))

        return BudgetDecision(
            stop_reason=stop_reason,
            wrapping=wrapping,
            last_turn=last_turn,
            signals=tuple(signals),
            per_call_cap_s=per_call_cap_s,
            wrapup_step_to_set=wrapup_step_to_set,
            tools_left=tools_left,
        )

    @staticmethod
    def _stop_reason(
        *,
        phase: BudgetPhase,
        turns_left: int | None,
        tools_left: int | None,
        remaining_hard: float | None,
        wrapup_turn: bool,
    ) -> BudgetStopReason | None:
        if turns_left is not None and turns_left <= 0:
            return BudgetStopReason.STEPS
        if remaining_hard is not None and remaining_hard <= 0:
            return BudgetStopReason.HARD_SECONDS
        if phase is BudgetPhase.DECIDE:
            return None
        if tools_left is not None and tools_left <= 0 and not wrapup_turn:
            return BudgetStopReason.TOOL_CALLS
        return None
