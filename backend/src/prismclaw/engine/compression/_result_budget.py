from __future__ import annotations

from typing import TYPE_CHECKING

from prismclaw.engine.context.context_constants import (
    CHARS_PER_TOKEN,
    CONTEXT_BLOCK_RATIO,
    RESULT_DYNAMIC_CHARS_FACTOR,
    SEGMENT_CAPS,
)

if TYPE_CHECKING:
    from prismclaw.engine.compression.zone_budget import ResolvedBudget


def _resolve_default_max_chars() -> int:
    """单条工具结果的字符上限（D30/D33：固定策略常量，不在配置面）。

    工具自身的 max_output_chars 属性覆盖仍由 resolve_max_output_chars 处理。
    """
    return SEGMENT_CAPS["result_per_result_chars"]


def _resolve_aggregate_budget_chars(resolved_budget: ResolvedBudget) -> int:
    """工具结果区聚合字符预算 = ``dynamic × 4 chars/token``，**没有绝对下界**。

    token 侧几何唯一来源是 ``ResolvedBudget.dynamic``——它由本轮主对话模型
    （``LoopRuntime.effective_model``）的毛窗口与档位算出。本函数只做
    token→字符换算，不再按模型 id 二次求窗口：那会是第二份几何，
    也会把摘要器模型（``context.compaction.model``）误当成本轮窗口来源。

    曾经这里是 ``max(2000, dynamic × 4)``。那个下界在小窗口上彻底失真：
    ``w=2048`` 时 ``d=122``，2000 字符 = ``d × 16.4``，等于整个
    ``effective_window`` 的 130%——"结果区预算比整个窗口还大"，压缩前置处理
    因此对小模型完全失效。去掉下界后 w ≥ 16384 与旧值逐字相同（旧下界在
    ``d ≥ 500`` 时本来就不生效），只有 w ≤ 8192 收紧，而那里正是它出问题的地方。
    """
    return resolved_budget.dynamic * RESULT_DYNAMIC_CHARS_FACTOR


def _resolve_context_block_aggregate_budget_chars(
    *,
    token_budget: int | None,
) -> int:
    """context block 聚合字符预算（D30/D33：比例固定，无配置、无绝对下界）。

    保留 headroom 语义：只按固定比例取 token_budget 的一部分。原先还有
    ``max(1200, ...)`` 的下界，与聚合预算的 2000 同族同病：``w=2048`` 时它是
    派生值（293）的 4 倍，属于"绝对字符数在小窗口失去意义"。
    """
    if token_budget is None or token_budget <= 0:
        return 0
    return int(token_budget * CHARS_PER_TOKEN * CONTEXT_BLOCK_RATIO)
