from __future__ import annotations

from pathlib import Path

import pytest

from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
    SkillCatalogEntry,
)
from prismclaw.engine.experts.scope import Scope
from prismclaw.engine.toolkit.registry.discovery import SkillSearchTool, ToolSearchTool
from prismclaw.engine.toolkit.registry.governance import resolve_registry_tool_governance
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.services.skills import SkillManifest


def _catalog() -> RuntimeCatalog:
    manifest = SkillManifest(name="review", description="合同审查 contract review")
    entry = SkillCatalogEntry(
        name="review",
        description=manifest.description,
        location="/contract-review/review/SKILL.md",
        instructions="",
        manifest=manifest,
        expert_name="contract-review",
    )
    return RuntimeCatalog(skill_entries=(entry,))


def _context(
    tmp_path: Path,
    catalog: RuntimeCatalog,
    owners: frozenset[str] = frozenset(),
) -> ToolContext:
    return ToolContext(
        workspace_id="ws",
        workspace_path=tmp_path,
        capability_catalog=catalog,
        session_scope=Scope(kind="none", tool_owners=owners),
    )


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"query": "合同审查"}, "不支持的参数：query"),
        ({"query_zh": "合同审查"}, "缺少必填参数 query_en"),
        ({"query_en": "contract review"}, "缺少必填参数 query_zh"),
        (
            {"query_zh": "  ", "query_en": "contract review"},
            "缺少必填参数 query_zh",
        ),
        (
            {"query_zh": 1, "query_en": "contract review"},
            "缺少必填参数 query_zh",
        ),
        (
            {"query_zh": "合同审查", "query_en": "contract review", "extra": 1},
            "不支持的参数：extra",
        ),
        (
            {"query_zh": "合" * 513, "query_en": "contract review"},
            "query_zh 超过 512 字符上限",
        ),
        (
            {"query_zh": "\x00\x01\x7f", "query_en": "contract review"},
            "缺少必填参数 query_zh",
        ),
    ],
)
async def test_invalid_queries_return_actionable_error(
    args: dict[str, object], expected: str, tmp_path: Path
) -> None:
    catalog = _catalog()
    tool = SkillSearchTool(capability_catalog=catalog)

    result = await tool.execute(args, _context(tmp_path, catalog))  # type: ignore[arg-type]

    assert result.is_error is True
    assert expected in result.content[0].text


@pytest.mark.asyncio()
async def test_valid_queries_accept_call_id_and_render_qualified_ref(tmp_path: Path) -> None:
    catalog = _catalog()
    tool = SkillSearchTool(capability_catalog=catalog)

    result = await tool.execute(
        {
            "_call_id": "call-1",
            "query_zh": "合同审查",
            "query_en": "contract review",
        },
        _context(tmp_path, catalog, frozenset({"contract-review"})),
    )

    assert result.is_error is False
    assert "`contract-review:review`" in result.content[0].text
    assert "query_zh" not in result.content[0].text


def test_tool_descriptions_share_bilingual_and_retry_contract() -> None:
    from prismclaw.engine.toolkit.registry.discovery import ToolSearchTool

    for tool in (SkillSearchTool, ToolSearchTool):
        assert "query_zh 和 query_en" in tool.description
        assert "同一意图成功检索一次即可" in tool.description
        assert "有效零结果先读完整索引" in tool.description
        assert "精确再查" in tool.description
        assert tool.parameters["required"] == ["query_zh", "query_en"]


class _Tool:
    tool_class = "read"
    effect_class = "pure_read"
    side_effect = False

    def __init__(self, name: str, *, deferred: bool) -> None:
        self.name = name
        self.description = f"{name} 数据检索 data lookup"
        self.deferred = deferred
        self.parameters = {"type": "object", "properties": {}}


def _resolved_toolset(
    registry: ToolRegistry,
    *,
    discovered: set[str] | None = None,
) -> object:
    return resolve_registry_tool_governance(
        registry,
        skill_invocation=None,
        discovered_tools=discovered,
    )


@pytest.mark.asyncio()
async def test_tool_discovery_records_only_new_deferred_tools(tmp_path: Path) -> None:
    registry = ToolRegistry()
    registry.register(_Tool("visible_lookup", deferred=False))  # type: ignore[arg-type]
    registry.register(_Tool("deferred_lookup", deferred=True))  # type: ignore[arg-type]
    catalog = RuntimeCatalog(tool_registry=registry)
    search = ToolSearchTool(capability_catalog=catalog)
    context = ToolContext(
        workspace_id="ws",
        workspace_path=tmp_path,
        capability_catalog=catalog,
        resolved_toolset=_resolved_toolset(registry, discovered={"deferred_lookup"}),
        turn_state={
            "schema_version": "turn_state.v5",
            "discovered_tool_ledger": {
                "schema_version": "tool_discovery_ledger.v1",
                "records": [
                    {
                        "canonical_name": "deferred_lookup",
                        "query": "first",
                        "discovered_via": "tool_search",
                    }
                ],
            },
        },
    )

    result = await search.execute(
        {"query_zh": "数据检索", "query_en": "data lookup"}, context
    )

    assert result.is_error is False
    assert result.state_delta is None


@pytest.mark.asyncio()
async def test_zero_result_tool_index_does_not_unlock_deferred_tools(tmp_path: Path) -> None:
    registry = ToolRegistry()
    registry.register(_Tool("deferred_lookup", deferred=True))  # type: ignore[arg-type]
    catalog = RuntimeCatalog(tool_registry=registry)
    search = ToolSearchTool(capability_catalog=catalog)
    context = ToolContext(
        workspace_id="ws",
        workspace_path=tmp_path,
        capability_catalog=catalog,
        resolved_toolset=_resolved_toolset(registry),
    )

    result = await search.execute(
        {"query_zh": "@@@", "query_en": "@@@"}, context
    )

    assert result.is_error is False
    assert result.state_delta is None
    text = result.content[0].text
    assert "`deferred_lookup`" in text
    assert "精确检索命中后下一轮解锁" in text


async def test_no_match_fallback_does_not_truncate_after_forty(tmp_path: Path) -> None:
    entries = []
    for index in range(41):
        manifest = SkillManifest(name=f"skill-{index:02d}", description="other")
        entries.append(
            SkillCatalogEntry(
                name=manifest.name,
                description=manifest.description,
                location=f"/base/{manifest.name}/SKILL.md",
                instructions="",
                manifest=manifest,
            )
        )
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    tool = SkillSearchTool(capability_catalog=catalog)

    result = await tool.execute(
        {
            "query_zh": "不存在的能力xyz",
            "query_en": "nonexistent capability abc",
        },
        _context(tmp_path, catalog),
    )

    assert result.is_error is False
    assert "skill-40" in result.content[0].text
