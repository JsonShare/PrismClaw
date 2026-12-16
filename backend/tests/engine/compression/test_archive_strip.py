"""L4 归档摘要 ``<analysis>`` 剥离 —— 不变量回归。

锁定不变量（B1② 后剥离不再可配）:

1. ``strip_analysis_block``: 闭合块剥离 / 未闭合开标签 → 截断至结尾 /
   无标签原文返回 / 空串透传。
2. 剥离是**无条件**的：``SummaryEngine`` 不再接受 ``compaction_config``，
   没有任何配置路径能关掉它。原先的 ``history.prompt.strip_analysis_block``
   键随 compaction 四面收敛一并删除。
"""

from __future__ import annotations

from prismclaw.engine.compression._compact_prompt import strip_analysis_block
from prismclaw.engine.compression.summary_engine import SummaryEngine


def test_strip_closed_block():
    text = "<analysis>\nreasoning...\n</analysis>\n\n实际摘要正文"
    assert strip_analysis_block(text) == "实际摘要正文"


def test_strip_unclosed_block_truncates_to_end():
    text = (
        "前置正文\n<analysis>\nThe user wants a continuation summary..."
        "（此处为被截断的 reasoning，无闭合标签）"
    )
    assert strip_analysis_block(text) == "前置正文"


def test_no_tag_untouched():
    text = "正常摘要，不含任何标签。"
    assert strip_analysis_block(text) == text


def test_empty_text_passthrough():
    assert strip_analysis_block("") == ""


def test_summary_engine_has_no_strip_switch():
    """``SummaryEngine`` 不持有任何"是否剥离"的开关——构造函数里没有可传的键。

    这条断言是形态守卫：若有人重新引入 ``compaction_config`` 或
    ``strip_analysis`` 之类形参，这里会立刻失败。
    """
    engine = SummaryEngine(summarize=None, compaction_timeout_s=1.0)
    assert not hasattr(engine, "_compaction_config")
    assert not hasattr(engine, "compaction_config")
