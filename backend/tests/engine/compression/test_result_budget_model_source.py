"""结果区预算的模型口径（契约）：只认本轮主对话模型，不认摘要器模型。

背景（一键两义）：``context.compaction.model`` 曾被同时当成「摘要器模型」和
「结果区预算的模型」。运维为了摘要便宜把小窗口模型配给它，会连带缩小主回合的
工具结果区——两个语义被一个键绑死。

拆分后两侧各有唯一来源：

- 结果区预算 ← ``ResolvedBudget.dynamic``（本轮主模型的毛窗口 × 档位比例）；
- 摘要器选择 ← ``context.compaction.model``
  （另一半契约见 ``test_history_compaction_contract.py``）。

本文件的每个用例都拿「摘要器换成一个明显小窗口的模型」当武器：只要有人让结果区
再去看 ``compaction.model``，预算立刻掉到小模型量级。
"""

from __future__ import annotations

from types import SimpleNamespace

from prismclaw.engine.compression._result_budget import (
    _resolve_aggregate_budget_chars,
    _resolve_context_block_aggregate_budget_chars,
)
from prismclaw.engine.compression.result_compaction import (
    ResultCompactionTurn,
    compact_tool_results_for_turn,
)
from prismclaw.engine.compression.zone_budget import ResolvedBudget, complete, resolve
from prismclaw.engine.context.context_constants import (
    CHARS_PER_TOKEN,
    CONTEXT_BLOCK_RATIO,
    RESULT_DYNAMIC_CHARS_FACTOR,
)
from prismclaw.schema.agent.data_types import TextBlock
from prismclaw.schema.config.config import CompactionConfig
from prismclaw.schema.content.content_types import ToolResult

MAIN_WINDOW = 131_072
"""本轮主对话模型的毛窗口（131072 / 16384 落在 balanced 档）。"""

SUMMARIZER_WINDOW = 8_192
"""摘要器模型窗口：故意取小——它只是更便宜的摘要器，不构成本轮上下文窗口。"""


def _turn_budget(window: int = MAIN_WINDOW) -> ResolvedBudget:
    """本轮预算：resolve（配置期）→ complete（实测壳长），与生产同源。"""
    return complete(resolve(window=window, max_output=16_384, tools_wire=6_400), shell=6_400)


def _deps(*, summarizer_model: str) -> SimpleNamespace:
    """最小 deps：不提供任何模型窗口查询能力。

    结果区预算若回退到「按模型 id 查窗口」，这里会直接 AttributeError——
    查表本身就是第二份几何来源，拆分后不该再出现（该 port 已删除）。
    """
    return SimpleNamespace(
        config=SimpleNamespace(
            context=SimpleNamespace(compaction=CompactionConfig(model=summarizer_model)),
        ),
        llm=SimpleNamespace(default_model="main-chat-model"),
        tools=SimpleNamespace(get=lambda _name: None),
        ports=SimpleNamespace(
            persist_tool_result_sync=lambda **_kwargs: None,
            is_persisted_content=lambda _text: False,
        ),
    )


def _compact(*, summarizer_model: str, budget: ResolvedBudget) -> ResultCompactionTurn:
    return compact_tool_results_for_turn(
        tool_calls=[{"id": "call-1", "function": {"name": "bash", "arguments": "{}"}}],
        results=[ToolResult(tool_call_id="call-1", content=[TextBlock(text="ok")])],
        deps=_deps(summarizer_model=summarizer_model),
        resolved_budget=budget,
    )


def test_result_zone_budget_derives_from_turn_budget_only() -> None:
    """结果区预算 = 本轮预算的 dynamic 段换算成字符，与摘要器模型无关。"""
    budget = _turn_budget()

    turn = _compact(summarizer_model="tiny-summarizer", budget=budget)

    assert turn.aggregate_budget_chars == budget.dynamic * RESULT_DYNAMIC_CHARS_FACTOR


def test_swapping_summarizer_model_leaves_result_zone_budget_unchanged() -> None:
    """核心契约：只换摘要器模型，主回合工具结果区预算一字不动。

    小窗口摘要器若仍是本函数的窗口来源，预算会从 49152 掉到 1964（w=8192 的 d×4）。
    """
    budget = _turn_budget()

    tiny = _compact(summarizer_model="tiny-summarizer", budget=budget)
    large = _compact(summarizer_model="same-window-as-main", budget=budget)

    assert tiny.aggregate_budget_chars == large.aggregate_budget_chars
    # 守住「这个断言真能抓到回归」：小模型口径确实给出另一个数。
    summarizer_window_budget = _resolve_aggregate_budget_chars(_turn_budget(SUMMARIZER_WINDOW))
    assert summarizer_window_budget != tiny.aggregate_budget_chars


def test_result_zone_budget_scales_with_main_model_window() -> None:
    """预算随主模型窗口缩放：小模型的会话拿到小结果区，大模型拿到大结果区。"""
    small = _resolve_aggregate_budget_chars(_turn_budget(32_768))
    large = _resolve_aggregate_budget_chars(_turn_budget(MAIN_WINDOW))

    assert small < large


def test_result_zone_char_budget_has_no_absolute_floor() -> None:
    """字符预算严格随窗口缩放：没有"比整个窗口还大"的绝对下界。

    实测回归（B3）：旧实现 ``max(2000, dynamic × 4)`` 在 ``w=2048``（``d=122``）上
    给出 2000 字符 = ``d × 16.4``、占 ``effective_window`` 的 130%——结果区预算
    比整个窗口还大，压缩前置处理对小模型完全失效。现在两个字符预算都只有系数。
    """
    for window in (2_048, 4_096, 8_192, 16_384, 32_768, 131_072):
        budget = _turn_budget(window)
        aggregate = _resolve_aggregate_budget_chars(budget)
        assert aggregate == budget.dynamic * RESULT_DYNAMIC_CHARS_FACTOR
        # 换算回 token 后必须装得进本轮窗口（下界失效时这里会红）。
        assert aggregate // CHARS_PER_TOKEN <= budget.effective_window

        block_aggregate = _resolve_context_block_aggregate_budget_chars(
            token_budget=budget.dynamic
        )
        assert block_aggregate == int(
            budget.dynamic * CHARS_PER_TOKEN * CONTEXT_BLOCK_RATIO
        )
        assert block_aggregate // CHARS_PER_TOKEN <= budget.effective_window


def test_result_zone_char_budget_is_monotonic_in_window() -> None:
    """窗口越大，结果区字符预算越大（无平台期 = 无绝对下界）。"""
    aggregates = [
        _resolve_aggregate_budget_chars(_turn_budget(window))
        for window in (2_048, 4_096, 8_192, 16_384, 32_768, 131_072)
    ]
    assert aggregates == sorted(aggregates)
    assert len(set(aggregates)) == len(aggregates), f"存在平台期（疑似余留绝对下界）: {aggregates}"
