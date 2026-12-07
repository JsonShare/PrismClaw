from __future__ import annotations

import httpx
import pytest

from lightrag_mcp.config import DEFAULT_ENABLED_TOOLS, Settings
from lightrag_mcp.evidence import normalize_query_response
from lightrag_mcp.tools import ALL_TOOLS, register_tools


def _all_names():
    return {spec.name for spec in ALL_TOOLS}


def test_all_tools_implemented():
    # V2 附录 A 列 30 行，其中 get_documents 判定为"删除（无此端点）"，
    # 按修正后实际实现 29 个工具。
    assert len(ALL_TOOLS) == 29
    assert len(_all_names()) == 29, "工具名重复"


def test_default_whitelist_is_exactly_10_read_tools():
    enabled = Settings().enabled_tool_names
    assert enabled == set(DEFAULT_ENABLED_TOOLS.split(","))
    assert len(enabled) == 10
    # 白名单内全部是查询类
    by_name = {spec.name: spec for spec in ALL_TOOLS}
    for name in enabled:
        assert by_name[name].annotations.read_only_hint is True, f"{name} 不是只读工具"


def test_write_tools_exist_but_not_in_default_whitelist():
    enabled = Settings().enabled_tool_names
    write_names = {s.name for s in ALL_TOOLS if s.annotations.destructive_hint}
    assert write_names, "应有写类工具"
    assert write_names.isdisjoint(enabled), "写工具不应在默认白名单"


def test_readonly_endpoints_have_consistent_annotations():
    """只读端点（含未注册的 get_track_status/get_knowledge_graph）注解必须一致。"""
    by_name = {spec.name: spec for spec in ALL_TOOLS}
    for name in ("get_track_status", "get_knowledge_graph"):
        ann = by_name[name].annotations
        assert ann.read_only_hint is True, f"{name} 是只读端点，不应标 destructive"
        assert ann.destructive_hint is False
    # 真正会改数据的工具才标 destructive
    for name in ("insert_text", "delete_document", "clear_documents", "delete_entity"):
        assert by_name[name].annotations.destructive_hint is True


def test_register_tools_only_registers_whitelisted():
    captured = []

    class FakeMCP:
        def add_tool(self, fn, **kwargs):
            captured.append(kwargs["name"])

    enabled = {"query", "query_data", "delete_document"}
    registered = register_tools(FakeMCP(), enabled)
    assert set(registered) == enabled
    assert set(captured) == enabled
    assert "insert_text" not in captured


def test_query_response_normalization_uses_real_fields_only():
    payload = {
        "response": "根据指南建议...",
        "references": [
            {
                "reference_id": "ref-1",
                "file_path": "guide-a.md",
                "content": ["chunk1"],
                "invented_field": "should-not-leak",  # 臆造字段必须被剔除
            }
        ],
        "response_time": 1.5,
        "llm_generated": True,
    }
    out = normalize_query_response(payload, "高血压用药")
    assert out["response"] == "根据指南建议..."
    assert out["references"][0]["reference_id"] == "ref-1"
    assert "invented_field" not in out["references"][0]
    ev = out["search_evidence"]
    assert set(ev) == {
        "query",
        "search_hit_count",
        "usable_source_count",
        "extractable_source_count",
        "provider_statuses",
        "has_public_evidence",
    }
    assert ev["search_hit_count"] == 1
    assert ev["has_public_evidence"] is True


@pytest.mark.asyncio
async def test_query_tool_calls_real_endpoint_and_returns_evidence(monkeypatch):
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        return httpx.Response(
            200,
            json={
                "response": "指南推荐 A。",
                "references": [{"reference_id": "r1", "file_path": "g.md"}],
                "llm_generated": True,
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://mock") as client:
        monkeypatch.setattr("lightrag_mcp.tools.get_client", lambda: client)
        from lightrag_mcp.tools import tool_query

        result = await tool_query("高血压", mode="naive", top_k=3)
    assert result.is_error is False
    assert seen == [("POST", "/query")]
    assert "指南推荐 A" in result.content[0].text
    assert result.structured_content["search_evidence"]["search_hit_count"] == 1


@pytest.mark.asyncio
async def test_query_tool_invalid_mode_is_error():
    from lightrag_mcp.tools import tool_query

    result = await tool_query("x", mode="bogus")
    assert result.is_error is True
    assert "无效 mode" in result.content[0].text


@pytest.mark.asyncio
async def test_upstream_500_becomes_explainable_error(monkeypatch):
    def handler(_request):
        return httpx.Response(500, json={"detail": "Internal server error"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://mock"
    ) as client:
        monkeypatch.setattr("lightrag_mcp.tools.get_client", lambda: client)
        from lightrag_mcp.tools import tool_query

        result = await tool_query("x")
    assert result.is_error is True
    assert "服务异常" in result.content[0].text
    assert "Internal server error" not in result.content[0].text  # 不暴露堆栈/上游 detail
