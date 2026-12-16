from __future__ import annotations

from typing import Any

from prismclaw.engine.execution.control.completion import (
    Criterion,
    CriterionOutcome,
    ReviewResult,
)
from prismclaw.engine.execution.control.delivery_manifest import (
    build_delivery_manifest,
    compact_delivery_for_parent,
)
from prismclaw.schema.agent.task_runtime import EvidenceRecord


def _subagent_record(
    evidence_id: str = "ev-1",
    *,
    created_at_epoch_ms: int | None = None,
    **facts: Any,
) -> EvidenceRecord:
    return EvidenceRecord(
        evidence_id=evidence_id,
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        tool_name="sub_agent",
        status="ok",
        origin="subagent",
        created_at_epoch_ms=created_at_epoch_ms or 1000,
        delivery_facts=facts,
    )


def test_plain_question_without_members_stays_open_and_has_no_gate() -> None:
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[],
        review=ReviewResult(()),
        has_explicit_contract=False,
    )
    assert manifest.outcome == "open"
    assert manifest.requirement_source == "none"
    assert manifest.requested_items == []
    assert manifest.gaps == []


def test_accepted_intake_needs_input_is_not_complete() -> None:
    record = _subagent_record(
        members=[
            {
                "task_id": "pt:intake",
                "agent_name": "intake-counsel",
                "execution_status": "success",
                "submission_status": "accepted",
                "handoff_id": "H-1",
                "handoff_status": "needs_user_input",
                "artifact_status": "no_file_refs",
            }
        ],
        open_questions=["缺少转账凭证"],
    )
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[record],
        has_explicit_contract=False,
    )
    assert manifest.outcome == "needs_input"
    assert manifest.submission_counts == {"accepted": 1}
    assert manifest.selected_members[0]["handoff_id"] == "H-1"
    assert manifest.open_questions == ["缺少转账凭证"]


def test_missing_member_artifact_is_partial_but_unselected_members_are_absent() -> None:
    record = _subagent_record(
        members=[
            {
                "task_id": "pt:procedure",
                "agent_name": "procedure-counsel",
                "execution_status": "success",
                "submission_status": "accepted",
                "artifact_status": "missing",
                "missing_artifacts": ["outbox/deadlines.md"],
            }
        ],
        artifacts=[],
    )
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[record],
        has_explicit_contract=False,
    )
    assert manifest.outcome == "partial"
    assert len(manifest.selected_members) == 1
    assert all(member["agent_name"] != "research-counsel" for member in manifest.selected_members)


def test_explicit_contract_complete_only_with_passing_review() -> None:
    criterion = Criterion("file_nonempty", target="sessions/root/outbox/memo.md")
    review = ReviewResult((CriterionOutcome(criterion, "met", ("file-ev",)),))
    record = _subagent_record(
        members=[
            {
                "task_id": "pt:procedure",
                "execution_status": "success",
                "submission_status": "accepted",
            }
        ],
        artifacts=[
            {
                "path": "sessions/root/outbox/memo.md",
                "member_run_id": "child-run",
                "verified": True,
            }
        ],
    )
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[record],
        review=review,
        has_explicit_contract=True,
    )
    assert manifest.outcome == "complete_verified"
    assert manifest.requirement_source == "explicit_contract"
    assert manifest.requested_items[0]["status"] == "met"
    assert manifest.final_artifact_refs[0]["verified"] is True

    failed = ReviewResult((CriterionOutcome(criterion, "unmet"),))
    partial = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[record],
        review=failed,
        has_explicit_contract=True,
    )
    assert partial.outcome == "partial"
    assert partial.gaps == ["产物为空：sessions/root/outbox/memo.md"]


def test_needs_input_takes_priority_over_passing_contract() -> None:
    criterion = Criterion("file_nonempty", target="sessions/root/outbox/memo.md")
    review = ReviewResult((CriterionOutcome(criterion, "met", ("file-ev",)),))
    record = _subagent_record(
        members=[
            {
                "task_id": "pt:intake",
                "submission_status": "accepted",
                "handoff_status": "needs_user_input",
            }
        ],
        open_questions=["缺少转账凭证"],
    )
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[record],
        review=review,
        has_explicit_contract=True,
    )
    assert manifest.outcome == "needs_input"
    assert manifest.requested_items[0]["status"] == "met"
    assert manifest.open_questions == ["缺少转账凭证"]


def test_rejected_wait_is_partial_not_needs_input() -> None:
    rejected = _subagent_record(
        evidence_id="ev-rejected",
        members=[
            {
                "task_id": "pt:intake",
                "lifecycle": "one_shot",
                "submission_status": "rejected",
                "handoff_status": "needs_user_input",
                "partial_reason": "提交被拒绝",
            }
        ],
        open_questions=["未验收文本中的问题"],
        partial_reasons=["提交被拒绝"],
    )
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[rejected],
    )
    assert manifest.outcome == "partial"
    assert manifest.open_questions == []
    assert manifest.submission_counts == {"rejected": 1}


def test_latest_accepted_for_same_execution_clears_historical_wait() -> None:
    old = _subagent_record(
        evidence_id="ev-old",
        created_at_epoch_ms=1000,
        members=[
            {
                "task_id": "pt:intake",
                "submission_status": "accepted",
                "handoff_status": "needs_user_input",
                "open_questions": ["旧问题"],
            }
        ],
        open_questions=["旧问题"],
        partial_reasons=["旧原因"],
    )
    new = EvidenceRecord(
        evidence_id="ev-new",
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        tool_name="sub_agent",
        status="ok",
        origin="subagent",
        created_at_epoch_ms=2000,
        delivery_facts={
            "members": [
                {
                    "task_id": "pt:intake",
                    "submission_status": "accepted",
                    "handoff_status": "completed",
                }
            ]
        },
    )
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[old, new],
    )
    assert manifest.outcome == "open"
    assert manifest.open_questions == []
    assert "旧原因" not in manifest.gaps


def test_accepted_break_flag_is_not_a_partial_execution() -> None:
    record = _subagent_record(
        members=[
            {
                "task_id": "pt:procedure",
                "submission_status": "accepted",
                "execution_status": "break_flag",
                "handoff_status": "completed",
            }
        ],
    )
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[record],
    )
    assert manifest.outcome == "open"


def test_contract_satisfied_waiting_final_remains_verified() -> None:
    criterion = Criterion("file_nonempty", target="sessions/root/outbox/memo.md")
    review = ReviewResult((CriterionOutcome(criterion, "met", ("file-ev",)),))
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[],
        review=review,
        has_explicit_contract=True,
        decision_verdict="PROCEED",
        terminal_reason=None,
    )
    assert manifest.outcome == "complete_verified"
    assert manifest.terminal_reason is None


def test_legacy_multi_member_questions_are_not_reattached_to_new_partial_batch() -> None:
    old = _subagent_record(
        evidence_id="ev-old-batch",
        created_at_epoch_ms=1000,
        members=[
            {
                "task_id": "pt:a",
                "submission_status": "accepted",
                "handoff_status": "needs_user_input",
            },
            {
                "task_id": "pt:b",
                "submission_status": "accepted",
                "handoff_status": "completed",
            },
        ],
        open_questions=["A 的旧问题", "B 的旧问题"],
        partial_reasons=["A 的旧原因"],
    )
    new = _subagent_record(
        evidence_id="ev-new-a",
        created_at_epoch_ms=2000,
        members=[
            {
                "task_id": "pt:a",
                "submission_status": "accepted",
                "handoff_status": "completed",
            }
        ],
    )
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[old, new],
    )
    assert manifest.open_questions == []
    assert manifest.gaps == []
    assert manifest.outcome == "open"


def test_budget_terminate_is_not_complete_verified_even_with_passing_review() -> None:
    criterion = Criterion("file_nonempty", target="sessions/root/outbox/memo.md")
    review = ReviewResult((CriterionOutcome(criterion, "met", ("file-ev",)),))
    record = _subagent_record(
        members=[{"task_id": "pt:procedure", "submission_status": "accepted"}],
    )
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[record],
        review=review,
        has_explicit_contract=True,
        decision_verdict="TERMINATE",
        terminal_reason="budget_iterations",
    )
    assert manifest.outcome == "partial"
    assert manifest.terminal_reason == "budget_iterations"


def test_scoped_wait_is_disclosed_but_does_not_block_unrelated_delivery() -> None:
    record = _subagent_record(
        members=[
            {
                "task_id": "pt:intake",
                "agent_name": "intake-counsel",
                "execution_status": "success",
                "submission_status": "accepted",
                "handoff_status": "needs_user_input",
                "affected_outputs": ["filing", "forum"],
                "open_questions": ["请补充管辖连接事实"],
            }
        ],
        open_questions=["请补充管辖连接事实"],
    )
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[record],
        has_explicit_contract=False,
    )
    assert manifest.outcome == "partial"
    assert manifest.outcome not in {"needs_input", "blocked"}
    assert any("filing, forum" in gap and "可继续" in gap for gap in manifest.gaps)
    assert manifest.open_questions == ["请补充管辖连接事实"]


def test_root_writes_and_sources_are_included_without_subagents() -> None:
    from prismclaw.schema.agent.task_runtime import SourceAttempt, SourceEvidence

    root_record = EvidenceRecord(
        evidence_id="ev-root",
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        tool_name="write",
        status="ok",
        origin="main",
        wrote_paths=["sessions/root/outbox/memo.md"],
        source_evidence=[
            SourceEvidence(
                access_scope="search_result_rows",
                tool_name="china-law-mcp:find_provision",
                retrieved_at="2026-12-09T00:00:00+00:00",
                coverage_incomplete=True,
            )
        ],
        source_attempts=[
            SourceAttempt(
                tool_name="china-law-mcp:find_provision",
                attempted_at="2026-12-09T00:00:00+00:00",
                status="success",
            ),
            SourceAttempt(
                tool_name="china-law-mcp:read_law",
                tool_call_id="call-denied",
                attempted_at="2026-12-09T00:01:00+00:00",
                status="denied",
                error_kind="denied",
            ),
            SourceAttempt(
                tool_name="china-law-mcp:search_law",
                tool_call_id="call-empty",
                attempted_at="2026-12-09T00:02:00+00:00",
                status="no_hit",
            ),
        ],
    )
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[root_record],
    )
    assert manifest.selected_members == []
    assert manifest.final_artifact_refs[0]["path"] == "sessions/root/outbox/memo.md"
    assert manifest.source_evidence_ids == ["ev-root:0"]
    assert manifest.source_attempt_counts == {"denied": 1, "no_hit": 1, "success": 1}
    assert compact_delivery_for_parent(manifest)["source_attempts"] == {
        "denied": 1,
        "no_hit": 1,
        "success": 1,
    }
    assert any("未搜索语料" in gap for gap in manifest.gaps)
    assert any("denied" in gap and "相关内容未取得" in gap for gap in manifest.gaps)


def test_other_run_records_are_not_counted() -> None:
    old = EvidenceRecord(
        evidence_id="ev-old",
        task_id="pt:root",
        run_id="old-run",
        session_id="root-session",
        tool_name="sub_agent",
        status="ok",
        origin="subagent",
        delivery_facts={"members": [{"task_id": "pt:old", "submission_status": "accepted"}]},
    )
    manifest = build_delivery_manifest(
        task_id="pt:root",
        run_id="root-run",
        session_id="root-session",
        evidence=[old],
    )
    assert manifest.selected_members == []
    assert manifest.outcome == "open"
