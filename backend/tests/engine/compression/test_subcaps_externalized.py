"""v5.3：子额度外置到单一常量表 契约测试。

subcaps 已从配置面删除（D31）：所有值只在 context_constants 定义一次。
"""

from __future__ import annotations

from prismclaw.engine.context import microcompact as mc
from prismclaw.engine.context.context_constants import (
    SEGMENT_CAPS,
    TOOL_RESULT_KEEP_RECENT,
    TOOL_RESULT_KEEP_RECENT_DEFAULT,
)
from prismclaw.infra.settings import load_settings


def test_subcaps_are_constants_not_config():
    settings = load_settings(force_reload=True)
    # 预算面零配置：agent.context 下只允许 compaction，不存在任何预算键
    assert set(settings.agent.context.model_dump()) == {"compaction"}

    # 原 subcaps 值现在来自单一常量表
    assert SEGMENT_CAPS["runtime_status"] == 500
    assert SEGMENT_CAPS["l1_snapshot"] == 650
    assert SEGMENT_CAPS["doc_inline_per_doc_tokens"] == 2500
    assert SEGMENT_CAPS["doc_inline_total_tokens"] == 7500
    assert SEGMENT_CAPS["max_constraints"] == 4
    assert SEGMENT_CAPS["reinject_file_tokens"] == 3200

    assert settings.memory.intent_bias["prefers_tooling_l3"] == 3
    assert settings.memory.intent_bias["requires_grounding_l2"] == 3


def test_microcompact_tiers_are_single_source():
    """分档只有 ``_TOOL_LIFECYCLE`` 一处来源，数值取自 ``TOOL_RESULT_KEEP_RECENT``。

    原 ``compaction.microcompact_keep_recent`` 覆写通道已删：默认空 dict 意味着
    恒走内置分档，那条通道只会在键名写错时静默失效。
    """
    assert not hasattr(mc, "_load_keep_recent_tiers")
    for tool, spec in mc._TOOL_LIFECYCLE.items():
        assert spec.keep_recent == TOOL_RESULT_KEEP_RECENT[tool]
    assert mc.keep_recent_for("read") == TOOL_RESULT_KEEP_RECENT["read"]
    # 未登记的工具（不在 _TOOL_LIFECYCLE）回退默认档
    assert mc.keep_recent_for("some_unregistered_tool") == TOOL_RESULT_KEEP_RECENT_DEFAULT
