from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from prismclaw.engine.compression.zone_budget import ResolvedBudget

CHARS_PER_TOKEN: Final = 4
"""字符/token 换算，只用于段级 cap 换算，不进 h 与任何阈值。"""

RESULT_DYNAMIC_CHARS_FACTOR: Final = 4
"""dynamic token → 字符的换算系数（结果区聚合字符预算 = ``dynamic × 本系数``）。"""

CONTEXT_BLOCK_RATIO: Final = 0.6
"""context block 占 token_budget 的默认比例。"""

RESULT_PER_RESULT_CHARS: Final = 8_000


def _resolve_default_max_chars() -> int:
    """单条工具结果的字符上限；工具自身的 max_output_chars 会覆盖它。"""
    return RESULT_PER_RESULT_CHARS


def _resolve_aggregate_budget_chars(resolved_budget: ResolvedBudget) -> int:
    """工具结果区聚合字符预算 = ``dynamic × 4 chars/token``，没有绝对下界。

    token 侧几何唯一来源是 ``ResolvedBudget.dynamic``；本函数只做 token→字符换算，
    不按模型 id 二次求窗口——那会是第二份几何，也会把摘要器模型误当成本轮窗口来源。

    不能加绝对下界：``w=2048`` 时 ``d=122``，2000 字符等于整个 ``effective_window``
    的 130%，结果区预算比整窗还大，压缩前置处理对小模型完全失效。
    """
    return resolved_budget.dynamic * RESULT_DYNAMIC_CHARS_FACTOR


def _resolve_context_block_aggregate_budget_chars(
    *,
    token_budget: int | None,
) -> int:
    """context block 聚合字符预算：只按固定比例取 token_budget 的一部分。

    同样不能加绝对下界——``w=2048`` 时 1200 字符是派生值（293）的 4 倍。
    """
    if token_budget is None or token_budget <= 0:
        return 0
    return int(token_budget * CHARS_PER_TOKEN * CONTEXT_BLOCK_RATIO)
