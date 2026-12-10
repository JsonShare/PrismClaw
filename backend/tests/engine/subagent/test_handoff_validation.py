from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from prismclaw.engine.subagent.core.handoff_validation import validate_handoff_object
from prismclaw.engine.subagent.core.result_acceptance import (
    apply_runtime_handoff_identity,
    validate_artifact_refs,
)
from prismclaw.engine.subagent.tool import SubAgentTool
from prismclaw.schema.content.content_types import (
    SubagentEnvelopeArtifact,
    TextBlock,
    ToolResult,
)
from prismclaw.schema.content.subagent import SubagentResultEnvelope


def _package(tmp_path: Path, schema: dict[str, object] | None = None) -> Path:
    root = tmp_path / "expert"
    references = root / "references"
    references.mkdir(parents=True)
    (references / "handoff-schema.json").write_text(
        json.dumps(
            schema
            or {
                "type": "object",
                "required": ["schema_version", "stage", "execution"],
                "properties": {
                    "schema_version": {"const": "1.0"},
                    "stage": {"type": "string"},
                    "execution": {
                        "type": "object",
                        "required": ["member_status"],
                        "properties": {"member_status": {"type": "string"}},
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    return root


def test_schema_validation_reports_valid_missing_and_invalid(tmp_path: Path) -> None:
    root = _package(tmp_path)
    valid = {
        "schema_version": "1.0",
        "stage": "evidence",
        "execution": {"member_status": "completed"},
    }
    assert validate_handoff_object(valid, expert_root=root)["status"] == "valid"
    assert validate_handoff_object(None, expert_root=root)["status"] == "not_provided"

    invalid = validate_handoff_object({"stage": "evidence"}, expert_root=root)
    assert invalid["status"] == "invalid"
    assert invalid["error_count"] >= 2
    assert any(error["path"] == "$.schema_version" for error in invalid["errors"])


def test_missing_or_outside_schema_is_not_loaded(tmp_path: Path) -> None:
    assert validate_handoff_object({}, expert_root=None)["status"] == "not_configured"
    assert validate_handoff_object({}, expert_root=tmp_path / "absent")["status"] == (
        "not_configured"
    )

    root = _package(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text('{"type": "object"}', encoding="utf-8")
    (root / "references" / "handoff-schema.json").unlink()
    (root / "references" / "handoff-schema.json").symlink_to(outside)
    assert validate_handoff_object({}, expert_root=root)["status"] == "not_configured"


def test_result_item_carries_handoff_validation_without_changing_success(tmp_path: Path) -> None:
    root = _package(tmp_path)
    envelope = SubagentResultEnvelope(
        summary="done",
        handoff={"schema_version": "9.9", "stage": "evidence"},
    )
    tool_result = ToolResult(
        tool_call_id="call-validation",
        content=[TextBlock(text=envelope.model_dump_json())],
        subagent_envelope=SubagentEnvelopeArtifact(result_envelope=envelope),
    )

    item = SubAgentTool._result_item(
        {"agent_name": "evidence-counsel", "outcome": "success", "tool_result": tool_result},
        expert_root=root,
    )

    assert item.status == "success"
    assert item.handoff_validation is not None
    assert item.handoff_validation["status"] == "invalid"
    assert item.envelope is not None and item.envelope.handoff is not None


def test_runtime_identity_fill_updates_parent_visible_envelope(tmp_path: Path) -> None:
    root = _package(tmp_path)
    envelope = SubagentResultEnvelope(summary="done", handoff={"stage": "evidence"})
    tool_result = ToolResult(
        tool_call_id="call-runtime-fill",
        content=[TextBlock(text=envelope.model_dump_json())],
        subagent_envelope=SubagentEnvelopeArtifact(
            agent_name="evidence-counsel",
            child_session_id="parent#sub:evidence",
            task_id="pt:evidence",
            result_envelope=envelope,
        ),
    )

    item = SubAgentTool._result_item(
        {
            "agent_name": "evidence-counsel",
            "task": "summarize evidence",
            "outcome": "success",
            "tool_result": tool_result,
        },
        expert_root=root,
        parent_agent="dispute-lead",
    )

    assert item.handoff_validation is not None
    assert item.handoff_validation["status"] == "valid"
    assert item.envelope is not None
    assert item.envelope.handoff is not None
    assert item.envelope.handoff["task_goal"] == "summarize evidence"
    assert item.envelope.handoff["to_agent"] == "dispute-lead"
    assert tool_result.subagent_envelope is not None
    assert tool_result.subagent_envelope.result_envelope == item.envelope
    assert '"task_goal":"summarize evidence"' in tool_result.content[0].text
    assert tool_result.subagent_envelope.final_text is None


def test_aggregate_uses_each_member_schema_root(tmp_path: Path) -> None:
    commercial_root = _package(tmp_path / "commercial")
    medical_root = _package(
        tmp_path / "medical",
        {
            "type": "object",
            "required": ["clinical_trial_id"],
            "properties": {"clinical_trial_id": {"type": "string"}},
        },
    )

    class _Catalog:
        def get_agent_entry(self, name: str) -> SimpleNamespace:
            root = commercial_root if name == "case-counsel" else medical_root
            return SimpleNamespace(expert_root=root)

    results = []
    for name, handoff in (
        (
            "case-counsel",
            {
                "schema_version": "1.0",
                "stage": "case",
                "execution": {"member_status": "completed"},
            },
        ),
        ("medical-counsel", {"schema_version": "1.0"}),
    ):
        envelope = SubagentResultEnvelope(summary=name, handoff=handoff)
        tool_result = ToolResult(
            tool_call_id=f"call-{name}",
            content=[TextBlock(text=envelope.model_dump_json())],
            subagent_envelope=SubagentEnvelopeArtifact(result_envelope=envelope),
        )
        results.append(
            {"agent_name": name, "outcome": "success", "tool_result": tool_result}
        )

    tool = SimpleNamespace(capability_catalog=_Catalog())
    aggregated = SubAgentTool._aggregate_results(tool, results, "call-aggregate")  # type: ignore[arg-type]

    assert aggregated.subagent_envelope is not None
    items = aggregated.subagent_envelope.results
    assert [item.handoff_validation["status"] for item in items] == ["valid", "invalid"]
    assert items[1].handoff_validation["errors"][0]["path"] == "$.clinical_trial_id"


def test_runtime_identity_fill_preserves_business_fields() -> None:
    handoff = {
        "from_agent": "model-chosen-value",
        "status": "partial",
        "workflow": "W2",
        "stage": "evidence",
        "execution": {"retrieval_status": "unavailable"},
    }
    enriched, filled = apply_runtime_handoff_identity(
        handoff,
        agent_name="case-counsel",
        task_goal="review original files",
        task_id="pt:123",
        parent_agent="dispute-lead",
        outcome="success",
    )

    assert enriched["from_agent"] == "model-chosen-value"
    assert enriched["status"] == "partial"
    assert enriched["workflow"] == "W2"
    assert enriched["execution"]["retrieval_status"] == "unavailable"
    assert enriched["schema_version"] == "1.0"
    assert enriched["task_id"] == "pt:123"
    assert enriched["to_agent"] == "dispute-lead"
    assert enriched["task_goal"] == "review original files"
    assert enriched["execution"]["member_status"] == "completed"
    assert "retry_count" not in enriched["execution"]
    assert "status" not in filled and "workflow" not in filled


def test_artifact_refs_are_checked_in_child_outbox(tmp_path: Path) -> None:
    child_session_id = "parent#sub:abc"
    session_name = "parent-sub-abc"
    outbox = tmp_path / "sessions" / session_name / "outbox"
    outbox.mkdir(parents=True)
    (outbox / "case.json").write_text("{}", encoding="utf-8")

    result = validate_artifact_refs(
        [
            "outbox/case.json",
            "outbox/missing.json",
            "request:req-1",
            "../outside.json",
        ],
        workspace_path=tmp_path,
        child_session_id=child_session_id,
    )

    assert result["status"] == "missing"
    assert result["missing"] == ["outbox/missing.json", "../outside.json"]
    assert result["checked"][0]["exists"] is True
    assert result["skipped_runtime_refs"] == ["request:req-1"]
