"""run 资源预算：配置、状态投影、策略与指令。

宿主只通过 :class:`BudgetPolicy` 判定资源，不自行比较步数、工具数与剩余
时间；消耗量的唯一存储是 checkpoint 里的 ``LoopState``。
"""

from prismclaw.engine.execution.control.budget.config import BudgetConfig
from prismclaw.engine.execution.control.budget.deadline import (
    absolute_deadline,
    capped_timeout_s,
    clock_now_for_origin,
    elapsed_seconds,
    is_epoch_origin,
    remaining_seconds,
)
from prismclaw.engine.execution.control.budget.decision import (
    BudgetDecision,
    BudgetPhase,
    BudgetSignal,
    BudgetStopReason,
)
from prismclaw.engine.execution.control.budget.directives import (
    CONTEXT_ADVISORY_SCOPE,
    Directive,
    DirectiveAudience,
    DirectiveStrength,
    render,
)
from prismclaw.engine.execution.control.budget.policy import BudgetPolicy
from prismclaw.engine.execution.control.budget.state import BudgetState

__all__ = [
    "CONTEXT_ADVISORY_SCOPE",
    "BudgetConfig",
    "BudgetDecision",
    "BudgetPhase",
    "BudgetPolicy",
    "BudgetSignal",
    "BudgetState",
    "BudgetStopReason",
    "absolute_deadline",
    "capped_timeout_s",
    "clock_now_for_origin",
    "elapsed_seconds",
    "is_epoch_origin",
    "remaining_seconds",
    "Directive",
    "DirectiveAudience",
    "DirectiveStrength",
    "render",
]
