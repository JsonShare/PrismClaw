"""D′：memory 工具的只读检索动作。

索引（<memory_index>）承诺「可以用 memory 工具的 search 检索」——这份测试
守住那个承诺：action=search 存在、只读可用（不要求写守卫）、返回可回指的
`[type|8位id]` 行并带真实日期（索引行已不承载时间）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from prismclaw.engine.toolkit.memory.memory_tools import MemoryTool
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.memory.memory_types import MemoryEntry


def _entry(entry_id: str, content: str, *, updated_at: float = 1764547200.0) -> MemoryEntry:
    return MemoryEntry(
        id=entry_id,
        layer="L2",
        type="fact",
        content=content,
        created_at=updated_at,
        updated_at=updated_at,
        status="active",
    )


class _Store:
    def __init__(self, entries: list[MemoryEntry]) -> None:
        self.entries = entries
        self.calls: list[dict[str, Any]] = []

    async def search(
        self,
        session_key: str,
        query: str,
        *,
        layers: list[str] | None = None,
        limit: int = 10,
        per_layer_limits: dict[str, int] | None = None,
        domain: str = "general",
    ) -> list[MemoryEntry]:
        self.calls.append({"session_key": session_key, "query": query, "layers": layers})
        return self.entries[:limit]


def _text(result: object) -> str:
    return "\n".join(block.text for block in result.content)  # type: ignore[attr-defined]


def _context() -> ToolContext:
    return ToolContext(workspace_id="w", workspace_path=Path("/tmp"), session_id="web:test")


def _tool(store: _Store) -> MemoryTool:
    # session_store 只在写入守卫里用到；search 不应该走到那里
    return MemoryTool(store, None)  # type: ignore[arg-type]


def test_search_is_an_advertised_action() -> None:
    assert "search" in MemoryTool.parameters["properties"]["action"]["enum"]
    assert "search" in MemoryTool.description
    # entry_id 的回指方式必须和记忆行的真实渲染一致（[type|8位id]）
    entry_desc = MemoryTool.parameters["properties"]["entry_id"]["description"]
    assert "8 位短 id" in entry_desc
    assert "memory_context" not in entry_desc


@pytest.mark.asyncio
async def test_search_returns_addressable_rows_with_date() -> None:
    store = _Store([_entry("abcdef1234567890", "kafka 部署要先迁移 schema")])
    result = await _tool(store).execute({"action": "search", "query": "kafka"}, _context())

    assert result.is_error is False
    text = _text(result)
    assert "[fact|abcdef12]" in text
    assert "kafka 部署要先迁移 schema" in text
    assert "2025-12-01" in text  # updated_at 的真实日期，替代已被删除的 age 字段
    assert store.calls[0]["layers"] == ["L2", "L3"]
    assert store.calls[0]["session_key"]  # 会话键已归一


@pytest.mark.asyncio
async def test_search_requires_query() -> None:
    result = await _tool(_Store([])).execute({"action": "search"}, _context())
    assert result.is_error is True
    assert "query" in _text(result)


@pytest.mark.asyncio
async def test_search_reports_empty_result() -> None:
    result = await _tool(_Store([])).execute(
        {"action": "search", "query": "不存在的主题"}, _context()
    )
    assert result.is_error is False
    assert "未检索到" in _text(result)


@pytest.mark.asyncio
async def test_search_clamps_limit() -> None:
    entries = [_entry(f"{i:032x}", f"记忆 {i}") for i in range(30)]
    store = _Store(entries)
    result = await _tool(store).execute(
        {"action": "search", "query": "记忆", "limit": 999}, _context()
    )
    assert result.is_error is False
    assert _text(result).count("\n- ") == 20
