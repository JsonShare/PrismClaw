"""回合 token 遥测的分区归属。

L1 索引在本轮改造中搬到了动态区（SDD D3 方案 A），但遥测仍按静态区取
`source="l1_snapshot"`，于是 `l1_tokens` 恒为 0——日志里看起来像「L1 没注入」。
这条用例把分区归属钉住：静态区只算 bootstrap，L1 记在 per-turn 名下。
"""

from __future__ import annotations

from prismclaw.engine.execution.query._turn_helpers import compute_turn_token_telemetry
from prismclaw.schema.content.context import ContextBlock, ContextPackLayout


def _block(source: str, zone: str, tokens: int) -> ContextBlock:
    return ContextBlock(
        id=source,
        source=source,
        zone=zone,
        content="x",
        estimated_tokens=tokens,
    )


def test_l1_index_is_counted_under_per_turn_not_static() -> None:
    layout = ContextPackLayout.from_blocks(
        [
            _block("bootstrap", "static", 100),
            _block("l1_snapshot", "dynamic", 620),
            _block("runtime_context", "dynamic", 40),
        ]
    )
    telemetry = compute_turn_token_telemetry(
        turn_context_layout=layout,
        assembled_plan=ContextPackLayout(),
        assembled_messages=[],
    )

    assert telemetry.l1_tokens == 620
    assert telemetry.bootstrap_tokens == 100
    assert telemetry.frozen_tokens == 100
    # per-turn = 非静态区总量 − memory_context（此处无记忆块）
    assert telemetry.per_turn_tokens == 660


def test_l1_is_not_double_counted_in_static() -> None:
    """静态区里没有 l1_snapshot 时 l1_tokens 必须是 0，而不是「按区取不到也算进去」。"""
    layout = ContextPackLayout.from_blocks([_block("bootstrap", "static", 100)])
    telemetry = compute_turn_token_telemetry(
        turn_context_layout=layout,
        assembled_plan=ContextPackLayout(),
        assembled_messages=[],
    )

    assert telemetry.l1_tokens == 0
    assert telemetry.frozen_tokens == 100
