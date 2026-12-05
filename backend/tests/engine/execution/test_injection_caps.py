"""T1-6 验收（SDD D11）：L1 注入上限与 subagents 目录 token 预算截断。"""

from __future__ import annotations

from typing import cast

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
from prismclaw.engine.execution.query._catalog_builder import (
    _build_available_subagents_catalog,
)
from prismclaw.engine.execution.query._static_context_types import (
    MAX_L1_SNAPSHOT_LINES,
    format_l1_snapshot,
)
from prismclaw.schema.memory.memory_types import MemoryEntry
from prismclaw.token_counting import count_text


def _l1_entry(entry_id: str, content: str, status: str = "active") -> MemoryEntry:
    return MemoryEntry(
        id=entry_id,
        layer="L1",
        type="fact",
        content=content,
        created_at=1.0,
        updated_at=1.0,
        status=status,
    )


def test_l1_snapshot_cap_with_trailer() -> None:
    entries = [_l1_entry(f"e{i}", f"记忆 {i}") for i in range(20)]
    text = format_l1_snapshot(entries)
    lines = text.splitlines()
    assert lines[0] == "<memory_index>"
    assert lines[-1] == "</memory_index>"
    body = lines[1:-1]
    assert len(body) == MAX_L1_SNAPSHOT_LINES + 1  # 15 条 + trailer
    assert body[-1].startswith("- …另有 5 条")


def test_l1_snapshot_excludes_entries_already_in_facts() -> None:
    """已以正文注入的条目不再进索引——索引是「尚未进正文」的清单。"""
    entries = [_l1_entry(f"entry-{i:04d}", f"记忆 {i}") for i in range(4)]
    text = format_l1_snapshot(entries, exclude_ids={"entry-0001"})
    assert "记忆 1" not in text
    assert "记忆 0" in text and "记忆 3" in text
    assert "…另有" not in text


def test_l1_snapshot_exclude_accepts_short_id() -> None:
    entries = [_l1_entry("abcdef1234567890", "短 id 命中的条目")]
    assert format_l1_snapshot(entries, exclude_ids={"abcdef12"}) == ""


def test_l1_snapshot_token_cap_bounds_output() -> None:
    entries = [_l1_entry(f"e{i}", "记忆片段内容" * 20) for i in range(20)]
    text = format_l1_snapshot(entries, token_cap=650)
    assert count_text(text) <= 650
    assert "…另有" in text


def test_l1_snapshot_does_not_mutate_input_order() -> None:
    """索引缓存返回的是同一 list 对象，渲染不得原地重排。"""
    entries = [_l1_entry(f"e{i}", f"记忆 {i}") for i in range(5)]
    before = [entry.id for entry in entries]
    format_l1_snapshot(entries)
    assert [entry.id for entry in entries] == before


def test_l1_snapshot_filters_non_active() -> None:
    entries = [
        _l1_entry("a", "active 条目"),
        _l1_entry("b", "archived 条目", status="archived"),
    ]
    text = format_l1_snapshot(entries)
    assert "active 条目" in text
    assert "archived 条目" not in text


class _FakeEntry:
    def __init__(self, index: int) -> None:
        self.name = f"agent-{index}"
        self.description = "d" * 200
        self.expert_name = "p"
        self.expert_description = "x" * 200


class _FakeCatalog:
    def __init__(self, count: int) -> None:
        self._entries = [_FakeEntry(i) for i in range(count)]

    def list_agent_entries(self) -> list[_FakeEntry]:
        return self._entries


def test_subagents_catalog_is_full_and_bounded() -> None:
    """目录全量返回（固定 prompt 只渲染核心子代理，体积由渲染侧裁剪）。"""
    entries = _build_available_subagents_catalog(
        capability_catalog=cast(RuntimeCatalog, _FakeCatalog(30)),
        tool_summaries=[("sub_agent", "desc")],
    )
    assert len(entries) == 30
    assert all(e.expert_name == "p" for e in entries)
    assert all(len(e.description) <= 101 for e in entries)  # 100 字 + 省略号


def test_subagents_catalog_empty_when_tool_absent() -> None:
    entries = _build_available_subagents_catalog(
        capability_catalog=cast(RuntimeCatalog, _FakeCatalog(5)),
        tool_summaries=[],
    )
    assert entries == ()
