"""截断回退条目的渲染语义（INV11 / 验收 28 的读路径）。

摘要被拒后走纯截断回退：`CompactionEntry.summary == ""`，
`details["fallback"] == "truncate"`。回退不伪造摘要，但也不能一声不响——
首次压缩就被拒时树上没有任何更早的摘要，模型看到的只有「对话突然变短」，
既无法解释，又会把「记不起」误当成自己漏读，于是反复回忆或重做。
"""

from __future__ import annotations

from prismclaw.engine.compression.history_compaction import build_continuation_phrase
from prismclaw.engine.context.projection_engine import render_system_reminder_content
from prismclaw.schema.agent.session import SessionHeader
from prismclaw.schema.session.projection import MessageProjector
from prismclaw.schema.session.types import CompactionEntry, MessageEntry, SessionTree


def _tree() -> SessionTree:
    tree = SessionTree(header=SessionHeader(id="sess-notice", workspace_id="ws", agent_id="ag"))
    tree.append(MessageEntry(id="m0", parent_id=None, role="user", content="第一问"))
    tree.append(MessageEntry(id="m1", parent_id="m0", role="assistant", content="第一答"))
    return tree


def _truncation(
    tree: SessionTree, entry_id: str, *, rejection: str, tokens_after: int | None = None
) -> None:
    details: dict[str, object] = {
        "fallback": "truncate",
        "rejection": rejection,
        "tokens_before": 120_000,
    }
    if tokens_after is not None:
        details["tokens_after"] = tokens_after
    tree.append(
        CompactionEntry(
            id=entry_id,
            parent_id=tree.leaf_id,
            summary="",
            first_kept_entry_id="m1",
            tokens_before=120_000,
            details=details,
        )
    )


def _summary(tree: SessionTree, entry_id: str) -> None:
    tree.append(
        CompactionEntry(
            id=entry_id,
            parent_id=tree.leaf_id,
            summary="<summary>更早那代摘要</summary>",
            first_kept_entry_id="m0",
            tokens_before=10,
            details={"boundary": {"source_head_entry_id": "m0", "source_tail_entry_id": "m1"}},
        )
    )


def _rendered(tree: SessionTree) -> list[str]:
    return [
        render_system_reminder_content(reminder)
        for reminder in MessageProjector(tree).build_runtime_meta_messages()
    ]


def test_first_compaction_rejected_still_tells_model_history_was_cut() -> None:
    """树上只有回退条目：必须渲染「超窗口丢弃」提示，且不冒充摘要、不带续接语。"""
    tree = _tree()
    _truncation(tree, "cut-1", rejection="length", tokens_after=30_000)

    meta = MessageProjector(tree).build_runtime_meta_messages()

    assert len(meta) == 1
    assert meta[0].entry_id == "cut-1"
    rendered = _rendered(tree)[0]
    assert "超出上下文窗口" in rendered
    assert "丢弃" in rendered
    # 真实 token 范围：模型能判断「消失了多少」。
    assert "120,000 → 30,000 tokens" in rendered
    assert "禁止编造" in rendered
    assert "请用户复述" in rendered
    # 没有摘要就不许摆出摘要的框架，也不许说「继续完成任务」。
    assert "压缩的早期对话摘要" not in rendered
    assert build_continuation_phrase(will_retry=True) not in rendered
    assert build_continuation_phrase(will_retry=False) not in rendered


def test_notice_omits_token_range_when_tokens_after_missing() -> None:
    """tokens_after 缺失时不给范围：编一个数字会变成模型的前提。"""
    tree = _tree()
    _truncation(tree, "cut-1", rejection="tool_call")

    rendered = _rendered(tree)[0]

    assert "超出上下文窗口" in rendered
    assert "上下文占用" not in rendered
    assert "tokens）" not in rendered


def test_real_summary_after_truncation_takes_precedence() -> None:
    """回退条目更靠前、真摘要更靠叶子：只渲染那条真摘要，回退提示不再叠一层。"""
    tree = _tree()
    _truncation(tree, "cut-1", rejection="length", tokens_after=30_000)
    _summary(tree, "gen2")

    meta = MessageProjector(tree).build_runtime_meta_messages()

    assert [reminder.entry_id for reminder in meta] == ["gen2"]
    assert meta[0].kind == "history_compaction_summary"
    assert "更早那代摘要" in (meta[0].summary_text or "")
    assert "超出上下文窗口" not in _rendered(tree)[0]


def test_older_summary_survives_truncation_of_its_window() -> None:
    """回退条目更靠叶子：更早那代摘要仍要渲染——它是那段历史仅存的记录。"""
    tree = _tree()
    _summary(tree, "gen1")
    _truncation(tree, "cut-2", rejection="length", tokens_after=30_000)

    meta = MessageProjector(tree).build_runtime_meta_messages()

    assert [reminder.entry_id for reminder in meta] == ["gen1", "cut-2"]
    assert "更早那代摘要" in (meta[0].summary_text or "")
    assert "超出上下文窗口" in _rendered(tree)[1]


def test_normal_compaction_entry_unchanged() -> None:
    """回归保护：正常压缩（有摘要、无 fallback）行为不变。"""
    tree = _tree()
    _summary(tree, "gen1")

    meta = MessageProjector(tree).build_runtime_meta_messages()

    assert len(meta) == 1
    assert meta[0].kind == "history_compaction_summary"
    assert meta[0].entry_id == "gen1"
    rendered = _rendered(tree)[0]
    assert "[SYSTEM NOTE:" in rendered
    assert "超出上下文窗口" not in rendered
