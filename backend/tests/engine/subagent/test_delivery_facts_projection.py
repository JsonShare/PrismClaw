from __future__ import annotations

from types import SimpleNamespace

from prismclaw.engine.execution.control.evidence import record_tool_evidence
from prismclaw.engine.subagent.tool import _build_delivery_facts
from prismclaw.schema.content.content_types import (
    RuntimeControlArtifact,
    SubagentResultItem,
    ToolResult,
)
from prismclaw.schema.content.subagent import SubagentResultEnvelope


def test_real_result_item_projection_feeds_latest_member_manifest() -> None:
    item = SubagentResultItem(
        name="intake-counsel",
        agent_id="ag:intake",
        run_id="child-run-2",
        lifecycle="persistent",
        status="success",
        submission_status="accepted",
        handoff_id="handoff-2",
        submitted_at="2026-12-09T12:00:00+00:00",
        envelope=SubagentResultEnvelope(
            handoff={"status": "completed"},
            open_questions=["后续问题"],
            partial_reason="仅完成部分核验",
        ),
        artifact_validation={"status": "valid", "checked": []},
    )
    facts = _build_delivery_facts(
        [item],
        raw_results=[
            {"task_id": "pt:followup", "purpose": "independent_review", "tool_result": None}
        ],
    )

    member = facts["members"][0]
    assert member["task_id"] == "pt:followup"
    assert member["purpose"] == "independent_review"
    assert member["agent_id"] == "ag:intake"
    assert member["lifecycle"] == "persistent"
    assert member["submitted_at"] == "2026-12-09T12:00:00+00:00"
    assert member["handoff_status"] == "completed"
    assert member["open_questions"] == ["后续问题"]
    assert member["partial_reason"] == "仅完成部分核验"
    assert set(facts) == {"members", "artifacts", "open_questions", "partial_reasons"}


def test_control_followup_runtime_fact_is_persisted_as_subagent_evidence() -> None:
    facts = {
        "members": [
            {
                "task_id": "pt:waiting",
                "agent_id": "ag:intake",
                "lifecycle": "persistent",
                "submission_status": "control_followup",
                "handoff_status": None,
            }
        ]
    }
    result = ToolResult(
        tool_call_id="call-control",
        content=[{"type": "text", "text": "sent"}],
        runtime_control=RuntimeControlArtifact(delivery_facts=facts),
    )
    record = record_tool_evidence(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        call=SimpleNamespace(name="subagent_control", arguments={}),
        result=result,
        before={},
        after={},
        workspace_root="/tmp",
        resolved_paths={},
    )
    assert record.origin == "main"
    assert record.tool_name == "subagent_control"
    assert record.delivery_facts == facts


def test_subagent_runtime_delivery_facts_enter_root_evidence() -> None:
    facts = {
        "members": [
            {
                "task_id": "pt:research",
                "agent_name": "research-counsel",
                "execution_status": "success",
                "submission_status": "accepted",
                "handoff_status": "completed",
            }
        ]
    }
    result = ToolResult(
        tool_call_id="call-subagent",
        content=[{"type": "text", "text": "done"}],
        runtime_control=RuntimeControlArtifact(delivery_facts=facts),
    )
    record = record_tool_evidence(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        call=SimpleNamespace(name="sub_agent", arguments={}),
        result=result,
        before={},
        after={},
        workspace_root="/tmp",
        resolved_paths={},
    )
    assert record.origin == "subagent"
    assert record.delivery_facts == facts
