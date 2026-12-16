"""段级 cap 的归属契约：不在配置面，只在各自的属主模块定义一次。"""

from __future__ import annotations

from prismclaw.engine.compression.file_reinjection import REINJECT_FILE_TOKENS
from prismclaw.engine.context import microcompact as mc
from prismclaw.engine.context.microcompact import (
    TOOL_RESULT_KEEP_RECENT,
    TOOL_RESULT_KEEP_RECENT_DEFAULT,
)
from prismclaw.engine.execution.query._turn_helpers import RUNTIME_STATUS_MAX_CHARS
from prismclaw.engine.execution.query.turn_preparation import L1_SNAPSHOT_TOKEN_CAP
from prismclaw.engine.execution.request.system_prompt import MAX_CONSTRAINTS
from prismclaw.engine.execution.skills.doc_inline import (
    DOC_INLINE_PER_DOC_TOKENS,
    DOC_INLINE_TOTAL_TOKENS,
)
from prismclaw.infra.settings import load_settings


def test_subcaps_are_constants_not_config():
    settings = load_settings(force_reload=True)
    # 预算面零配置：agent.context 下只允许 compaction，不存在任何预算键
    assert set(settings.agent.context.model_dump()) == {"compaction"}

    # 这些数值是校准/产品决策的结果，钉住以防被顺手改掉；每个值只在其属主模块
    # 出现一次（runtime_status / l1 / doc_inline / constraints / reinject）。
    assert RUNTIME_STATUS_MAX_CHARS == 500
    assert L1_SNAPSHOT_TOKEN_CAP == 650
    assert DOC_INLINE_PER_DOC_TOKENS == 2500
    assert DOC_INLINE_TOTAL_TOKENS == 7500
    assert MAX_CONSTRAINTS == 4
    assert REINJECT_FILE_TOKENS == 3200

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
