"""分区预算辅助函数（INV2）。

纯函数：无 IO、无 settings 依赖。所有分区值来自 ResolvedBudget，
本模块不读配置、不自行推导预算——zone_budget 是几何唯一实现。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from prismclaw.engine.compression.zone_budget import ResolvedBudget


@dataclass(frozen=True)
class ContextZones:
    """分区结果：全部由 ResolvedBudget 派生。"""

    system: int
    tools: int
    dynamic: int
    result: int


def resolve_runtime_zones(
    *,
    budget: ResolvedBudget | None,
    tools_wire: int,
) -> ContextZones:
    """absolute 模式分区入口：从唯一预算对象读分区值。"""
    if budget is None:
        # 无预算对象时不猜——分区全 0，由上层按无预算路径处理。
        return ContextZones(system=0, tools=int(tools_wire), dynamic=0, result=0)
    return ContextZones(
        system=budget.s_budget,
        tools=int(tools_wire),
        dynamic=budget.dynamic,
        result=budget.dynamic,
    )


def clamp_keep_recent(keep_recent_tokens: int, history_budget: int) -> int:
    """保留最近段不超过历史预算的 50%（系数来自常量表）。"""
    from prismclaw.engine.context.context_constants import KEEP_RECENT_CAP_RATIO

    return min(
        max(0, int(keep_recent_tokens)),
        max(0, int(KEEP_RECENT_CAP_RATIO * history_budget)),
    )
