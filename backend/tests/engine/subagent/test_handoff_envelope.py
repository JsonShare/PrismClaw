from __future__ import annotations

import json

from prismclaw.engine.subagent.core.contract import (
    build_context_snapshot,
    normalize_result_envelope_text,
    parse_subagent_result_envelope,
    render_result_envelope_handover,
    render_task_envelope,
)
from prismclaw.schema.content.subagent import SubagentResultEnvelope


def _handoff() -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "status": "needs_user_input",
        "agent_name": "intake-counsel",
        "task_goal": "借贷咨询",
        "workflow": "W2",
        "stage": "intake",
        "confirmed_facts": [{"id": "F1", "statement": "用户称交付现金"}],
        "missing_facts_or_files": [
            {"item": "借条签署人", "blocking": True, "question": "谁签字？"}
        ],
        "next_stage_questions": [],
    }


def test_structured_handoff_object_survives_normalization_and_handover() -> None:
    raw = {
        "summary": "已完成事实采集",
        "open_questions": ["借条由谁签署？"],
        "handoff": _handoff(),
    }

    normalized = normalize_result_envelope_text(raw)
    envelope = parse_subagent_result_envelope(normalized)

    assert envelope is not None
    assert envelope.handoff is not None
    assert envelope.handoff["stage"] == "intake"
    assert envelope.handoff["missing_facts_or_files"][0]["blocking"] is True
    assert envelope.open_questions == ["借条由谁签署？"]

    handover = render_result_envelope_handover(envelope)
    assert "handoff:" in handover
    assert '"stage": "intake"' in handover
    assert "借条签署人" in handover
    assert "open_questions:" in handover


def test_legacy_yaml_summary_is_promoted_only_when_it_is_a_handoff() -> None:
    yaml_text = (
        "stage: intake\n"
        "status: needs_user_input\n"
        "schema_version: '1.0'\n"
        "confirmed_facts: []\n"
        "missing_facts_or_files:\n"
        "  - question: 借条由谁签署？\n"
    )
    envelope = parse_subagent_result_envelope(json.dumps({"summary": yaml_text}))

    assert envelope is not None
    assert envelope.handoff is not None
    assert envelope.handoff["stage"] == "intake"
    assert envelope.handoff["missing_facts_or_files"][0]["question"] == "借条由谁签署？"


def test_markdown_summary_is_not_guessed_into_a_handoff() -> None:
    markdown = "## Intake 完成\n\n**状态**：`needs_user_input`\n\n- 请补充借条日期\n"
    envelope = parse_subagent_result_envelope(json.dumps({"summary": markdown}))

    assert envelope is not None
    assert envelope.handoff is None


def test_handoff_only_object_is_not_discarded() -> None:
    envelope = parse_subagent_result_envelope(
        normalize_result_envelope_text({"handoff": _handoff()})
    )

    assert envelope is not None
    assert envelope.summary == ""
    assert envelope.handoff is not None
    assert envelope.handoff["stage"] == "intake"


def test_legacy_yaml_summary_remains_unchanged() -> None:
    yaml_text = "schema_version: '1.0'\nstage: intake\nstatus: needs_user_input\n"
    envelope = SubagentResultEnvelope(summary=yaml_text, open_questions=["日期？"])

    handover = render_result_envelope_handover(envelope)

    assert yaml_text in handover
    assert "handoff:" not in handover
    assert "- 日期？" in handover


def test_non_object_handoff_is_discarded_not_stringified() -> None:
    raw = json.dumps({"summary": "x", "handoff": "stage: intake"})
    envelope = parse_subagent_result_envelope(raw)
    assert envelope is not None
    assert envelope.summary == "x"
    assert envelope.handoff is None
    assert any("handoff" in warning for warning in envelope.parse_warnings)


def test_object_confidence_is_preserved_and_does_not_invalidate_envelope() -> None:
    raw = {
        "summary": "证据缺口已登记",
        "handoff": _handoff(),
        "confidence_assessment": {
            "overall_confidence": "moderate",
            "rationale": "仅阅读摘要，未核全文",
        },
    }

    envelope = parse_subagent_result_envelope(json.dumps(raw))

    assert envelope is not None
    assert envelope.handoff is not None
    assert "overall_confidence" in envelope.confidence_assessment
    assert "moderate" in envelope.confidence_assessment
    assert "未核全文" in envelope.confidence_assessment


def test_large_handoff_keeps_priority_fields_and_names_omitted_keys() -> None:
    handoff = _handoff()
    handoff["evidence_matrix"] = [{"id": f"E{i}", "row": "x" * 500} for i in range(30)]
    handoff["evidence_gaps"] = ["缺少全文", "缺少事件率"]
    envelope = SubagentResultEnvelope(
        summary="已完成证据盘点",
        handoff=handoff,
        artifact_refs=["outbox/H1.md"],
    )

    rendered = render_result_envelope_handover(envelope)

    assert "handoff_summary" in rendered
    assert '"status": "needs_user_input"' in rendered
    assert "缺少全文" in rendered
    assert "evidence_matrix" in rendered
    assert "完整 handoff 未在本条展开" in rendered
    # Full structured data is not destroyed by render-time budgeting.
    assert envelope.handoff["evidence_matrix"] == handoff["evidence_matrix"]


def test_r5_fenced_envelope_with_prefix_keeps_handoff() -> None:
    payload = {
        "summary": "证据审阅完成",
        "handoff": {"evidence": [{"id": "E1"}], "execution": {"status": "partial"}},
        "findings": ["关键缺口"],
    }
    raw = f"以下是结构化结论：\n```json\n{json.dumps(payload, ensure_ascii=False)}\n```"

    envelope = parse_subagent_result_envelope(raw)

    assert envelope is not None
    assert envelope.summary == "证据审阅完成"
    assert envelope.handoff == payload["handoff"]
    assert envelope.parse_warnings == []


def test_r5_object_findings_are_preserved_without_rejecting_handoff() -> None:
    payload = {
        "summary": "程序核查完成",
        "handoff": {"deadlines": [{"id": "D1"}]},
        "findings": [{"id": "F1", "severity": "high", "finding": "期限待核验"}],
        "decisions": [{"id": "DEC1", "decision": "先核验证据"}],
        "open_questions": [{"id": "Q1", "question": "送达日是哪天？"}],
    }

    envelope = parse_subagent_result_envelope(json.dumps(payload, ensure_ascii=False))

    assert envelope is not None
    assert envelope.handoff == payload["handoff"]
    assert envelope.findings == payload["findings"]
    assert envelope.decisions == payload["decisions"]
    assert envelope.open_questions == payload["open_questions"]


def test_r5_one_invalid_action_object_does_not_discard_envelope() -> None:
    payload = {
        "summary": "案情重建完成",
        "handoff": {"stage_payload": {"issues": ["V2/V3"]}},
        "recommended_next_actions": [
            {"action": "法条检索", "priority": "high", "details": "核验变更规则"}
        ],
    }

    normalized = normalize_result_envelope_text(json.dumps(payload, ensure_ascii=False))
    envelope = parse_subagent_result_envelope(normalized)

    assert envelope is not None
    assert envelope.handoff == payload["handoff"]
    assert envelope.recommended_next_actions == payload["recommended_next_actions"]


def test_task_prompt_allows_object_handoff_without_nested_yaml_escaping() -> None:
    class DummyCtx:
        task_spec = None
        session_state = None
        context_engine = None
        task_id = "t1"
        request_id = "r1"
        decision_ledger_tail = []
        invoked_skill_state = None

    snapshot = build_context_snapshot(task="采集事实", parent_ctx=DummyCtx())
    prompt = render_task_envelope("采集事实", snapshot)

    assert "handoff" in prompt
    assert "JSON 对象" in prompt
    assert "完整 handoff 原文作为 summary 字符串" not in prompt
