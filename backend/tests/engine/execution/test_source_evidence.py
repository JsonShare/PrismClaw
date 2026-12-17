from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from prismclaw.engine.execution.control.evidence import record_tool_evidence
from prismclaw.engine.execution.control.source_evidence import (
    extract_source_items,
    parse_child_source_items,
)
from prismclaw.engine.toolkit.registry.tool_runtime import text_result
from prismclaw.schema.agent.task_runtime import SourceEvidence


def _result(structured: dict | None = None, *, text: str = "条文", is_error: bool = False):
    result = text_result("call-1", text)
    result.source_response = structured or {}
    result.is_error = is_error
    return result


def _extract(tool_name: str, result, *, arguments=None, **identity):
    return extract_source_items(
        tool_name=tool_name,
        arguments=arguments if arguments is not None else {"path": "china/民法典/585.md"},
        result=result,
        tool_call_id="call-1",
        **identity,
    )


def _receipt_and_attempt(items):
    receipts = [item for item in items if item.record_type == "evidence"]
    attempts = [item for item in items if item.record_type == "attempt"]
    return receipts, attempts


def _first_receipt(items):
    return _receipt_and_attempt(items)[0][0]


@pytest.mark.parametrize("tool_name", ["sub_agent", "subagent_control"])
def test_failed_member_control_result_still_records_evidence(tool_name: str) -> None:
    result = text_result("call-1", "control failed")
    result.is_error = True
    record = record_tool_evidence(
        task_id="pt:root",
        run_id="run-1",
        session_id="s1",
        call=SimpleNamespace(name=tool_name, arguments={}),
        result=result,
        before={},
        after={},
        workspace_root="/workspace",
        resolved_paths={},
    )
    assert record.status == "error"
    assert record.delivery_facts is None
    assert record.wrote_paths == []
    assert record.source_evidence == []
    assert record.source_attempts == []


def test_read_law_single_provision_is_excerpt_not_full_statute() -> None:
    result = _result(
        {
            "summary": "民法典第五百八十五条",
            "path": "china/民法典/第五百八十五条.md",
            "text": "约定的违约金过分高于造成的损失的，人民法院可以适当减少。",
            "in_force": True,
            "last_change": {"commit": "abc123def456"},
            "caveats": ["record ends 2026-12-01"],
        }
    )
    receipts, attempts = _receipt_and_attempt(_extract("china-law-mcp:read_law", result))
    assert len(receipts) == 1
    item = receipts[0]
    assert item.access_scope == "provision_excerpt"
    assert not hasattr(item, "full_text_verified")
    assert not hasattr(item, "in_force")
    assert not hasattr(item, "record_commit")
    assert item.locators == ["china/民法典/第五百八十五条.md"]
    assert item.request_sha256 and item.response_sha256
    assert "民法典" not in item.response_sha256
    assert "text" not in item.model_dump(mode="json")
    assert attempts[0].status == "success"


def test_metadata_and_citation_location_scopes() -> None:
    metadata = _extract(
        "china-law-mcp:read_law",
        _result({"text_chars": 12345}),
        arguments={"path": "china/民法典.md", "include_text": False},
    )[0]
    assert metadata.access_scope == "metadata_only"

    located = _extract(
        "china-law-mcp:resolve_citation",
        _result({"resolution": {"status": "resolved", "candidates": ["china/民法典/585.md"]}}),
        arguments={"citation": "民法典第585条"},
    )[0]
    assert located.access_scope == "citation_location_only"
    assert located.locators == ["民法典第585条", "china/民法典/585.md"]


def test_search_rows_truncation_and_coverage_are_not_legal_conclusions() -> None:
    found = _extract(
        "china-law-mcp:find_provision",
        _result(
            {
                "results": [{"path": "china/民法典/585.md", "heading": "第五百八十五条"}],
                "page": {"next_offset": 15},
                "not_searched_corpora": 998,
            }
        ),
        arguments={"query": "违约金"},
    )[0]
    assert found.access_scope == "search_result_rows"
    assert found.truncated is True
    assert found.coverage_incomplete is True
    assert found.locators == ["china/民法典/585.md"]
    assert not hasattr(found, "in_force")


def test_multiple_provisions_are_content_excerpt_until_complete_folder_is_proven() -> None:
    partial = _extract(
        "china-law-mcp:read_law",
        _result({"text": "第一条……", "folder": "china/民法典", "folder_files": 1260, "count": 2}),
        arguments={"path": "china/民法典"},
    )[0]
    assert partial.access_scope == "content_excerpt"

    complete = _extract(
        "china-law-mcp:read_law",
        _result({"text": "全部条款", "folder": "china/单行法", "folder_files": 2, "count": 2}),
        arguments={"path": "china/单行法"},
    )[0]
    assert complete.access_scope == "full_text"


def test_double_underscore_name_and_local_search_exclusion() -> None:
    items = _extract(
        "china-law-mcp__read_law",
        _result({"text": "条文"}),
        arguments={"path": "china/民法典/585.md"},
    )
    assert len(items) == 2
    assert items[0].tool_name == "china-law-mcp__read_law"

    for local_tool in (
        "skill_search",
        "tool_search",
        "search_experts",
        "recommend_experts",
        "read",
        "bash",
    ):
        assert (
            extract_source_items(
                tool_name=local_tool,
                arguments={"query": "x"},
                result=text_result("c", "local discovery"),
            )
            == []
        )


@pytest.mark.parametrize(
    ("status", "result", "expected_kind"),
    [
        (
            "denied",
            _result({"error": {"code": "permission_denied"}}, text="forbidden", is_error=True),
            "denied",
        ),
        (
            "timeout",
            _result({"error_code": "timeout"}, text="remote failed", is_error=True),
            "timeout",
        ),
        (
            "error",
            _result({"error": "upstream 500 with secret detail"}, text="failed", is_error=True),
            "tool_error",
        ),
    ],
)
def test_failures_have_attempt_only(status: str, result, expected_kind: str) -> None:
    receipts, attempts = _receipt_and_attempt(_extract("china-law-mcp:read_law", result))
    assert receipts == []
    assert len(attempts) == 1
    assert attempts[0].status == status
    assert attempts[0].error_kind == expected_kind
    assert not hasattr(attempts[0], "error_detail")
    assert "secret" not in attempts[0].model_dump_json()


def test_timeout_text_and_http_403_are_classified_without_structured_code() -> None:
    _, timeout = _receipt_and_attempt(
        _extract(
            "china-law-mcp:read_law",
            _result({}, text="request timed out after 100s", is_error=True),
        )
    )
    _, denied = _receipt_and_attempt(
        _extract(
            "web-search-mcp:fetch",
            _result({}, text="HTTP 403 Forbidden", is_error=True),
            arguments={"url": "https://example.com"},
        )
    )
    assert timeout[0].status == "timeout"
    assert denied[0].status == "denied"
    assert denied[0].error_kind == "http_403"


def test_zero_hit_has_no_receipt_but_attempt() -> None:
    receipts, attempts = _receipt_and_attempt(
        _extract(
            "china-law-mcp:find_provision",
            _result({"results": [], "summary": "nothing"}, text="No results found."),
            arguments={"query": "不存在的术语"},
        )
    )
    assert receipts == []
    assert [item.status for item in attempts] == ["no_hit"]


def test_empty_success_response_is_no_hit_not_empty_receipt() -> None:
    receipts, attempts = _receipt_and_attempt(
        _extract(
            "web-search-mcp:search",
            _result({"results": [], "result_count": 0}, text="No usable sources were found."),
            arguments={"query": "x"},
        )
    )
    assert receipts == []
    assert attempts[0].status == "no_hit"


def test_missing_provision_and_unresolved_citation_are_not_success_receipts() -> None:
    missing, read_attempts = _receipt_and_attempt(
        _extract(
            "china-law-mcp:read_law",
            _result({"summary": "not found", "text": None, "why": "missing"}),
        )
    )
    unresolved, citation_attempts = _receipt_and_attempt(
        _extract(
            "china-law-mcp:resolve_citation",
            _result({"resolution": {"status": "not_a_citation", "candidates": []}}),
            arguments={"citation": "不是引用"},
        )
    )
    assert missing == [] and read_attempts[0].status == "no_hit"
    assert unresolved == [] and citation_attempts[0].status == "no_hit"


def test_canonical_single_provision_path_controls_scope() -> None:
    item = _first_receipt(
        _extract(
            "china-law-mcp:read_law",
            _result({"path": "china/national/acts/民法典/第0585条.md", "text": "条文"}),
            arguments={"path": "china/民法典/第五百八十五条"},
        )
    )
    assert item.access_scope == "provision_excerpt"


def test_mcp_timeout_sets_structured_error_code() -> None:
    import asyncio

    import mcp.types as mcp_types

    from prismclaw.engine.mcp.adapter import MCPToolAdapter
    from prismclaw.schema.services.mcp_settings import McpServerConfig

    async def _timeout(*_args):
        raise TimeoutError

    tool = mcp_types.Tool(name="read_law", inputSchema={"type": "object"})
    adapter = MCPToolAdapter(
        server_name="china-law-mcp",
        remote_tool=tool,
        server_config=McpServerConfig(name="china-law-mcp", command="echo", call_timeout_seconds=1),
        group=SimpleNamespace(call_tool=_timeout),
        sdk_key="read_law",
    )
    result = asyncio.run(adapter.execute({}, SimpleNamespace(tool_call_id="call-timeout")))
    assert result.is_error is True
    assert result.metadata == {"error_code": "timeout"}
    _, attempts = _receipt_and_attempt(
        _extract("china-law-mcp:read_law", result, arguments={"path": "x.md"})
    )
    assert attempts[0].status == "timeout"
    assert attempts[0].error_kind == "timeout"


def test_root_record_splits_and_deduplicates_child_identity() -> None:
    items = _extract(
        "china-law-mcp:read_law",
        _result({"text": "条文"}),
        child_run_id="child-run",
        child_session_id="child-session",
    )
    child_payload = [item.model_dump(mode="json") for item in items]
    child = SimpleNamespace(
        source_evidence=child_payload,
        results=[],
        run_id="child-run",
        child_session_id="child-session",
    )
    result = text_result("sub-call", "done")
    result.subagent_envelope = child
    record = record_tool_evidence(
        task_id="pt:root-task",
        run_id="root-run",
        session_id="root-session",
        call=SimpleNamespace(name="sub_agent", arguments={}),
        result=result,
        before={},
        after={},
        workspace_root="/tmp/ws",
        resolved_paths={},
        preserved_source_evidence=child_payload,
    )
    assert record.run_id == "root-run"
    assert record.origin == "subagent"
    assert len(record.source_evidence) == 1
    assert len(record.source_attempts) == 1
    source = record.source_evidence[0]
    assert source.child_run_id == "child-run"
    assert source.child_session_id == "child-session"
    assert record.source_attempts[0].child_run_id == "child-run"


def test_batch_child_results_keep_each_member_identity() -> None:
    first = _extract(
        "china-law-mcp:read_law",
        _result({"text": "第一条"}),
        child_run_id="child-a",
        child_session_id="session-a",
    )
    second = _extract(
        "web-search-mcp:search",
        _result({"results": []}, text="No results found."),
        arguments={"query": "x"},
        child_run_id="child-b",
        child_session_id="session-b",
    )
    envelope = SimpleNamespace(
        source_evidence=[],
        run_id=None,
        child_session_id=None,
        results=[
            SimpleNamespace(
                run_id="child-a",
                child_session_id="session-a",
                source_evidence=[item.model_dump(mode="json") for item in first],
            ),
            SimpleNamespace(
                run_id="child-b",
                child_session_id="session-b",
                source_evidence=[item.model_dump(mode="json") for item in second],
            ),
        ],
    )
    result = text_result("sub-call", "done")
    result.subagent_envelope = envelope
    record = record_tool_evidence(
        task_id="pt:root",
        run_id="root",
        session_id="root-s",
        call=SimpleNamespace(name="sub_agent", arguments={}),
        result=result,
        before={},
        after={},
        workspace_root="/tmp/ws",
        resolved_paths={},
    )
    assert [(item.child_run_id, item.access_scope) for item in record.source_evidence] == [
        ("child-a", "provision_excerpt")
    ]
    assert [(item.child_run_id, item.status) for item in record.source_attempts] == [
        ("child-a", "success"),
        ("child-b", "no_hit"),
    ]


def test_invalid_untagged_or_old_child_payloads_are_skipped() -> None:
    valid = SourceEvidence(
        tool_name="china-law-mcp:read_law",
        retrieved_at="2026-12-09T00:00:00+00:00",
        access_scope="metadata_only",
    ).model_dump(mode="json")
    old = {
        "record_type": "evidence",
        "tool_name": "china-law-mcp:read_law",
        "retrieval_kind": "metadata",
        "retrieved_at": "2026-12-09T00:00:00+00:00",
        "full_text_verified": True,
    }
    evidence, attempts = parse_child_source_items(
        [valid, old, {"tool_name": "bad"}, {"status": "timeout"}, "not-an-object"],
        child_run_id="child",
    )
    assert len(evidence) == 1
    assert evidence[0].child_run_id == "child"
    assert attempts == []


@pytest.mark.parametrize(
    "field",
    [
        "retrieval_kind",
        "text_scope",
        "full_text_verified",
        "in_force",
        "record_commit",
        "source_kind",
        "server_name",
        "remote_tool",
    ],
)
def test_deleted_source_fields_are_rejected(field: str) -> None:
    payload = {
        "tool_name": "china-law-mcp:read_law",
        "retrieved_at": "2026-12-09T00:00:00+00:00",
        field: True,
    }
    with pytest.raises(ValidationError):
        SourceEvidence.model_validate(payload)


def test_lightrag_reference_and_external_http_locator_have_no_source_kind() -> None:
    internal = _extract(
        "lightrag-mcp:query",
        _result(
            {"references": [{"file_path": "knowledge/guide.pdf"}], "results": [{"content": "摘要"}]}
        ),
        arguments={"query": "违约金"},
    )[0]
    assert internal.access_scope == "search_result_rows"
    assert internal.locators == ["knowledge/guide.pdf"]
    assert not hasattr(internal, "source_kind")

    web = _extract(
        "custom-search:query",
        _result({"references": [{"url": "https://example.com/source"}]}),
        arguments={"query": "违约金"},
    )[0]
    assert web.locators == ["https://example.com/source"]


def test_unknown_server_search_mode_is_not_external_source() -> None:
    result = _result({"results": [{"content": "内部摘要"}]})
    result.reference_artifact = SimpleNamespace(search_evidence={"mode": "web_search"})
    assert (
        extract_source_items(
            tool_name="unknown-internal:search",
            arguments={"query": "x"},
            result=result,
        )
        == []
    )
