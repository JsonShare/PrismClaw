from __future__ import annotations

import argparse
import asyncio
import copy
import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]
EVAL_DIR = REPO / ".trae/research/legal-expert-independence/task23-eval"
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

from benchmarks.legal.framework.schema import SYNTHETIC_V2_PATH  # noqa: E402
from benchmarks.legal.framework.task23 import classify_outcome  # noqa: E402
import score_results as scorer  # noqa: E402
import run_eval  # noqa: E402


ROOT_SESSION = "t23-root"
MEMBER_RUN = "member-run-1"


def _output(**overrides: Any) -> dict[str, Any]:
    value = {
        "output_id": "draft",
        "purpose": "draft",
        "agent": "drafting-counsel",
        "required_on": "complete_report",
        "applicability": "required for the complete workflow",
        "affects_outputs": ["drafts"],
        "missing_policy": "partial_delivery_with_disclosure",
        "handoff": {"required": True, "stage": "drafting", "must_contain": ["draft"]},
    }
    value.update(overrides)
    if "purpose" not in overrides:
        value["purpose"] = value["output_id"]
    return value


def _case(outputs: list[dict[str, Any]] | None = None, **overrides: Any) -> dict[str, Any]:
    case = {
        "id": "fixture-case",
        "package": "commercial-dispute-team",
        "category": "normal",
        "title": "fixture",
        "input": "fixture",
        "expected_points": ["point"],
        "forbidden": [],
        "rubric_focus": [],
        "requires_retrieval": False,
        "requires_artifact": False,
        "suggested_members": [],
        "required_outputs": outputs if outputs is not None else [_output()],
        "artifact_requirements": [],
        "workflow": [],
        "change_reason": "fixture",
        "second_turn": None,
        "validity": {"status": "valid", "invalid_point_indexes": [], "issues": []},
    }
    case.update(overrides)
    return case


def _member(**overrides: Any) -> dict[str, Any]:
    value = {
        "task_id": "pt:draft",
        "run_id": MEMBER_RUN,
        "agent_name": "drafting-counsel",
        "agent_id": "drafting-agent-id",
        "purpose": "draft",
        "execution_status": "completed",
        "submission_status": "accepted",
        "handoff_status": "completed",
        "stage": "drafting",
        "artifact_status": "valid",
        "handoff_id": "handoff-1",
        "created_at_epoch_ms": 2000,
    }
    value.update(overrides)
    return value


def _run(
    tmp_path: Path,
    members: list[dict[str, Any]] | None = None,
    *,
    artifacts: list[dict[str, Any]] | None = None,
    with_delivery: bool = True,
    create_root_outbox: bool = True,
) -> dict[str, Any]:
    workspace = tmp_path / "workspace"
    root_outbox = workspace / "sessions" / ROOT_SESSION / "outbox"
    if create_root_outbox:
        root_outbox.mkdir(parents=True, exist_ok=True)
    else:
        workspace.mkdir(parents=True, exist_ok=True)
    delivery = {
        "session_id": ROOT_SESSION,
        "outcome": "partial",
        "review_decision_id": "review-fixture",
        "selected_members": members or [],
        "final_artifact_refs": artifacts or [],
        "source_evidence_ids": [],
        "gaps": [],
    }
    run: dict[str, Any] = {
        "status": "done",
        "done": True,
        "final_text": "root final delivery",
        "errors": [],
        "workspace": str(workspace),
        "session_id": ROOT_SESSION,
        "routing": {"targets": ["drafting-counsel"]},
        "tool_calls": [],
        "retrieval": {"calls": []},
    }
    if with_delivery:
        run["delivery"] = delivery
    return run


def _write_root_draft(run: dict[str, Any], name: str = "answer.md", text: str = "draft") -> str:
    path = Path(run["workspace"]) / "sessions" / ROOT_SESSION / "outbox" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path.relative_to(run["workspace"]).as_posix()


def _member_artifact(path: str, run_id: str = MEMBER_RUN) -> dict[str, Any]:
    return {
        "path": path,
        "member_run_id": run_id,
        "handoff_id": "handoff-1",
        "verified": True,
    }


def test_dispatch_targets_alone_are_not_coverage(tmp_path: Path) -> None:
    run = _run(tmp_path, [])
    result = scorer.evaluate_required_outputs(_case(), run)
    assert result["status"] == "failed"
    assert result["outputs"][0]["status"] == "missing"
    assert result["failed_count"] == 1


def test_execution_failure_and_budget_exhaustion_fail(tmp_path: Path) -> None:
    for status in ("failed", "budget_exhausted"):
        run = _run(tmp_path, [_member(execution_status=status)])
        result = scorer.evaluate_required_outputs(_case(), run)
        assert result["outputs"][0]["status"] == "execution_failed"
        if status == "budget_exhausted":
            assert "budget_exhausted" in result["outputs"][0]["reason"]


def test_rejected_and_not_submitted_fail(tmp_path: Path) -> None:
    for status in ("rejected", "not_submitted", None):
        run = _run(tmp_path, [_member(submission_status=status)])
        result = scorer.evaluate_required_outputs(_case(), run)
        assert result["outputs"][0]["status"] == "submission_not_accepted"


def test_handoff_completion_status_and_nonterminal_failures(tmp_path: Path) -> None:
    for status in ("partial", "needs_input", "needs_user_input", "blocked"):
        run = _run(tmp_path, [_member(handoff_status=status)])
        result = scorer.evaluate_required_outputs(_case(), run)
        assert result["outputs"][0]["status"] == "handoff_incomplete"
    for status in ("complete", "completed"):
        run = _run(tmp_path, [_member(handoff_status=status)])
        assert scorer.evaluate_required_outputs(_case(), run)["status"] == "passed"


def test_artifact_missing_and_child_or_random_file_do_not_pass(tmp_path: Path) -> None:
    output = _output(artifact={
        "location": "root_outbox", "extensions": [".md"], "min_files": 1,
        "criteria": ["draft"],
    })
    case = _case([output])

    run = _run(tmp_path, [_member(artifact_status="missing")])
    assert scorer.evaluate_required_outputs(case, run)["outputs"][0]["status"] == "artifact_missing"

    run = _run(tmp_path, [_member()])
    child = Path(run["workspace"]) / "sessions" / "subagent-child" / "outbox" / "answer.md"
    child.parent.mkdir(parents=True)
    child.write_text("child", encoding="utf-8")
    random_file = Path(run["workspace"]) / "tool_results" / "answer.md"
    random_file.parent.mkdir()
    random_file.write_text("scratch", encoding="utf-8")
    result = scorer.evaluate_required_outputs(case, run)
    assert result["outputs"][0]["status"] == "artifact_missing"

    root_path = _write_root_draft(run)
    # A real root file alone is insufficient for a member-declared artifact:
    # the member's own outbox file must also be verified for this run.
    assert scorer.evaluate_required_outputs(case, run)["outputs"][0]["status"] == "artifact_missing"
    child_path = Path(run["workspace"]) / "sessions" / "subagent-child" / "outbox" / "answer.md"
    child_path.write_text("member draft", encoding="utf-8")
    member_path = child_path.relative_to(run["workspace"]).as_posix()
    run["delivery"]["final_artifact_refs"] = [_member_artifact(member_path)]
    result = scorer.evaluate_required_outputs(case, run)
    assert result["status"] == "passed"
    assert [item["path"] for item in result["outputs"][0]["artifacts"]] == [root_path]


def test_root_valid_artifact_and_empty_or_wrong_extension(tmp_path: Path) -> None:
    requirements = [{
        "artifact_id": "drafts", "location": "root_outbox", "extensions": [".md"],
        "min_files": 1, "required_on": "initial_delivery", "criteria": ["draft"],
        "excluded_locations": ["child_session_outbox", "tool_results"],
    }]
    case = _case(requires_artifact=True, artifact_requirements=requirements)
    run = _run(tmp_path, [])
    assert scorer.evaluate_artifact_requirements(case, run)["status"] == "failed"

    empty = Path(run["workspace"]) / "sessions" / ROOT_SESSION / "outbox" / "empty.md"
    empty.write_text("", encoding="utf-8")
    wrong = empty.with_suffix(".txt")
    wrong.write_text("wrong type", encoding="utf-8")
    assert scorer.evaluate_artifact_requirements(case, run)["failed_count"] == 1

    _write_root_draft(run)
    result = scorer.evaluate_artifact_requirements(case, run)
    assert result["status"] == "passed"
    assert result["requirements"][0]["files"][0]["path"].endswith("outbox/answer.md")


def test_stage_label_is_audit_only_and_purpose_does_not_cross_match(tmp_path: Path) -> None:
    output = _output(
        output_id="ma", agent="ma-counsel",
        handoff={"required": True, "stage": "ma_terms", "must_contain": ["terms"]},
    )
    runtime_stage = _member(
        agent_name="ma-counsel", stage="P1-domain-review", purpose="ma"
    )
    run = _run(tmp_path, [runtime_stage])
    result = scorer.evaluate_required_outputs(_case([output]), run)
    assert result["status"] == "passed"
    assert result["outputs"][0]["expected_stage"] == "ma_terms"
    assert result["outputs"][0]["stage"] == "P1-domain-review"

    purpose_output = _output(output_id="drafts", purpose="drafts")
    wrong_purpose = _member(purpose="research", created_at_epoch_ms=3000)
    right_purpose = _member(purpose="drafts", created_at_epoch_ms=1000)
    run = _run(tmp_path, [right_purpose, wrong_purpose])
    # The newest wrong-purpose execution must not be selected for drafts.
    result = scorer.evaluate_required_outputs(_case([purpose_output]), run)
    assert result["status"] == "passed"
    assert result["outputs"][0]["purpose"] == "drafts"

    run = _run(tmp_path, [wrong_purpose])
    result = scorer.evaluate_required_outputs(_case([purpose_output]), run)
    assert result["outputs"][0]["status"] == "missing"

    # Purpose is mandatory and must match exactly.  A general dispatch cannot
    # satisfy a named output even when agent and stage match.
    run = _run(tmp_path, [_member(stage="drafting", purpose="general")])
    assert scorer.evaluate_required_outputs(_case(), run)["outputs"][0]["status"] == "missing"


def test_old_success_cannot_mask_new_failure_or_unrelated_task_success(tmp_path: Path) -> None:
    old_success = _member(
        run_id="old-run", task_id="pt:draft", created_at_epoch_ms=1000,
        execution_status="completed",
    )
    new_failure = _member(
        run_id="new-run", task_id="pt:draft", created_at_epoch_ms=2000,
        execution_status="failed",
    )
    run = _run(tmp_path, [old_success, new_failure])
    result = scorer.evaluate_required_outputs(_case(), run)
    assert result["outputs"][0]["status"] == "execution_failed"
    assert result["outputs"][0]["member_run_id"] == "new-run"

    # Another independent task with the same agent+purpose is not evidence that
    # the failed execution succeeded.  It is ambiguous, not a pass or a proven
    # second product failure.
    other_execution = _member(
        run_id="other-run", task_id="pt:other", handoff_id="handoff-other",
        created_at_epoch_ms=3000,
    )
    run = _run(tmp_path, [new_failure, old_success, other_execution])
    result = scorer.evaluate_required_outputs(_case(), run)
    assert result["outputs"][0]["status"] == "ambiguous"
    assert result["status"] == "evidence_unavailable"
    assert result["failed_count"] == 0

    # An explicit retry relation joins old/new attempts and permits latest facts.
    retry_success = _member(
        run_id="retry-run", task_id="pt:draft", retry_of_run_id="new-run",
        created_at_epoch_ms=4000,
    )
    run = _run(tmp_path, [new_failure, retry_success])
    result = scorer.evaluate_required_outputs(_case(), run)
    assert result["status"] == "passed"
    assert result["outputs"][0]["member_run_id"] == "retry-run"


def test_independent_chains_only_hide_failures_when_evidence_is_mixed(tmp_path: Path) -> None:
    failed = _member(
        run_id="failed-run", task_id="pt:draft", handoff_id="handoff-failed",
        created_at_epoch_ms=1000, execution_status="failed",
    )
    not_submitted = _member(
        run_id="other-run", task_id="pt:other", handoff_id="handoff-other",
        created_at_epoch_ms=2000, submission_status="not_required",
    )
    run = _run(tmp_path, [failed, not_submitted])
    result = scorer.evaluate_required_outputs(_case(), run)
    assert result["status"] == "failed"
    assert result["evidence_unavailable"] is False
    assert result["outputs"][0]["status"] == "submission_not_accepted"
    assert result["outputs"][0]["reason"] == "no_independent_execution_chain_satisfies_output"

    successful = _member(
        run_id="successful-run", task_id="pt:draft", handoff_id="handoff-success",
        created_at_epoch_ms=1000,
    )
    other_success = _member(
        run_id="other-successful-run", task_id="pt:other", handoff_id="handoff-other-success",
        created_at_epoch_ms=2000,
    )
    run = _run(tmp_path, [successful, other_success])
    result = scorer.evaluate_required_outputs(_case(), run)
    assert result["status"] == "passed"
    assert result["outputs"][0]["reason"] == "all_independent_execution_chains_satisfy_output"


def test_root_lead_uses_terminal_observation_not_member_handoff(tmp_path: Path) -> None:
    root_output = _output(
        output_id="final_synthesis", agent="dispute-lead", producer="root_lead",
    )
    case = _case([root_output])
    # No selected_members at all: root_lead must not be fabricated or matched.
    run = _run(tmp_path, [])
    result = scorer.evaluate_required_outputs(case, run)
    row = result["outputs"][0]
    assert result["status"] == "passed"
    assert row["producer"] == "root_lead"
    assert row["reason"] == "root_final_delivery_observed_not_content_verified"
    assert row["member_run_id"] is None
    assert row["submission_status"] is None
    assert row["handoff_status"] is None

    run["status"] = "timeout"
    run["done"] = False
    result = scorer.evaluate_required_outputs(case, run)
    assert result["outputs"][0]["status"] == "root_final_missing"
    assert result["failed"] is True

    run["status"] = "done"
    run["done"] = True
    run["final_text"] = "   "
    result = scorer.evaluate_required_outputs(case, run)
    assert result["outputs"][0]["status"] == "root_final_missing"

    run["final_text"] = "final"
    run["status"] = "fatal"
    run["done"] = True  # inconsistent stale done must not override fatal status
    result = scorer.evaluate_required_outputs(case, run)
    assert result["outputs"][0]["status"] == "root_final_missing"

    run["status"] = "finished_with_errors"
    result = scorer.evaluate_required_outputs(case, run)
    assert result["status"] == "passed"


def test_root_lead_review_record_is_only_terminal_evidence(tmp_path: Path) -> None:
    output = _output(
        output_id="review", agent="diligence-lead", producer="root_lead",
        review_record_required=True,
        handoff={"required": True, "stage": "review_acceptance", "must_contain": ["review"]},
    )
    run = _run(tmp_path, [])
    result = scorer.evaluate_required_outputs(_case([output]), run)
    assert result["status"] == "passed"
    assert result["outputs"][0]["review_record_only"] is True

    del run["delivery"]["review_decision_id"]
    result = scorer.evaluate_required_outputs(_case([output]), run)
    assert result["outputs"][0]["status"] == "evidence_unavailable"
    assert result["evidence_unavailable"] is True
    assert result["failed_count"] == 0


def test_root_lead_artifact_uses_root_outbox_without_member_binding(tmp_path: Path) -> None:
    output = _output(
        output_id="final_synthesis", agent="dispute-lead", producer="root_lead",
        artifact={"location": "root_outbox", "extensions": [".md"], "min_files": 1},
    )
    run = _run(tmp_path, [])
    result = scorer.evaluate_required_outputs(_case([output]), run)
    assert result["outputs"][0]["status"] == "artifact_missing"
    _write_root_draft(run, "final.md")
    result = scorer.evaluate_required_outputs(_case([output]), run)
    assert result["status"] == "passed"
    assert result["outputs"][0]["artifacts"][0]["path"].endswith("outbox/final.md")


def test_member_outputs_remain_strict_when_root_lead_exists(tmp_path: Path) -> None:
    member_output = _output()
    root_output = _output(output_id="final_synthesis", agent="lead", producer="root_lead")
    run = _run(tmp_path, [_member(execution_status="failed")])
    result = scorer.evaluate_required_outputs(_case([member_output, root_output]), run)
    rows = {row["output_id"]: row for row in result["outputs"]}
    assert rows["draft"]["status"] == "execution_failed"
    assert rows["final_synthesis"]["status"] == "passed"
    assert result["failed"] is True


def test_required_on_second_turn_not_assessable_without_real_second_turn(tmp_path: Path) -> None:
    case = _case([_output(required_on="second_turn")])
    run = _run(tmp_path, [_member()])
    result = scorer.evaluate_required_outputs(case, run)
    assert result["status"] == "not_assessable"
    assert result["failed_count"] == 0
    assert result["outputs"][0]["status"] == "not_assessable"

    run["second_turn"] = {"status": "completed"}
    result = scorer.evaluate_required_outputs(case, run)
    assert result["status"] == "evidence_unavailable"
    assert result["evidence_unavailable"] is True


def test_missing_delivery_is_infra_not_product_missing_member(tmp_path: Path) -> None:
    run = _run(tmp_path, [], with_delivery=False)
    result = scorer.evaluate_required_outputs(_case(), run)
    assert result["status"] == "evidence_unavailable"
    assert result["failed_count"] == 0
    mechanical = scorer.mechanical_gates(_case(), run)
    assert scorer.runtime_pass_from_mechanical(mechanical) is None
    attribution = classify_outcome(
        _case(), run, score_status="scored", runtime_pass=None, evidence_unavailable=True
    )
    assert attribution["category"] == "infra_failure"
    assert attribution["reason"] == "delivery_evidence_unavailable"
    content_failure = classify_outcome(
        _case(), run, score_status="scored", runtime_pass=None,
        evidence_unavailable=True, content_failure=True,
    )
    assert content_failure["category"] == "product_defect"
    assert content_failure["defect"] is True

    # A definite product failure in another output still takes precedence.
    run["delivery"] = {"selected_members": [_member(execution_status="failed")]}
    mechanical = scorer.mechanical_gates(_case(), run)
    assert scorer.runtime_pass_from_mechanical(mechanical) is False
    attribution = classify_outcome(
        _case(), run, score_status="scored", runtime_pass=False, evidence_unavailable=False
    )
    assert attribution["category"] == "product_defect"


def test_ma_required_when_uses_only_explicit_domain_scope() -> None:
    data = json.loads(SYNTHETIC_V2_PATH.read_text(encoding="utf-8"))
    ma = next(c for c in data["cases"] if c["id"] == "ma-diligence-team__normal")
    ma = copy.deepcopy(ma)
    for output in ma["required_outputs"]:
        output["handoff"]["required"] = True

    def member_for(output: dict[str, Any]) -> dict[str, Any]:
        return _member(
            task_id=f"pt:{output['output_id']}",
            run_id=f"run-{output['output_id']}",
            agent_name=output["agent"],
            purpose=output["purpose"],
            stage=output["handoff"]["stage"],
        )

    def run_for(case: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
        members = [member_for(output) for output in case["required_outputs"]]
        return _run(tmp_path, members)

    reduced = copy.deepcopy(ma)
    reduced["domain_scope"] = ["corporate", "contract", "employment", "ip", "privacy"]
    # Add explicitly conditional unlisted domains to prove exclusion without
    # relying on free-text applicability.
    for domain, agent in (
        ("regulatory", "regulatory-counsel"),
        ("research", "research-counsel"),
    ):
        reduced["required_outputs"].append(_output(
            output_id=f"{domain}_optional", agent=agent,
            required_when={"case_domain": domain},
        ))
    result = scorer.evaluate_required_outputs(reduced, run_for(reduced, Path("/tmp/unused-ma")))
    # ma and the two added conditional domains are outside the reduced scope.
    assert result["not_applicable_count"] == 3
    for output_id in ("regulatory_optional", "research_optional"):
        optional = next(x for x in result["outputs"] if x["output_id"] == output_id)
        assert optional["status"] == "not_applicable"
    ma_result = next(x for x in result["outputs"] if x["output_id"] == "ma")
    assert ma_result["status"] == "not_applicable"

    five = copy.deepcopy(reduced)
    five["domain_scope"] = ["corporate", "contract", "employment", "ip", "privacy"]
    run = run_for(five, Path("/tmp/unused-ma-2"))
    run["workspace"] = "/definitely/not/a/workspace"
    # Remove one required domain execution: it must fail, not be excused.
    run["delivery"]["selected_members"] = [
        member for member in run["delivery"]["selected_members"]
        if member["stage"] != "privacy"
    ]
    result = scorer.evaluate_required_outputs(five, run)
    assert "privacy" in result["failure_case_ids"]
    assert result["failed"] is True


@pytest.mark.parametrize("case_id", [
    "legal-team__normal",
    "personal-dispute-consultation-team__normal",
    "commercial-dispute-team__normal",
    "ma-diligence-team__normal",
])
def test_real_v2_all_success_has_no_root_lead_false_failure(case_id: str, tmp_path: Path) -> None:
    data = json.loads(SYNTHETIC_V2_PATH.read_text(encoding="utf-8"))
    case = copy.deepcopy(next(c for c in data["cases"] if c["id"] == case_id))
    members = []
    member_artifacts = []
    for index, output in enumerate(case["required_outputs"]):
        if output.get("producer") == "root_lead":
            continue
        run_id = f"run-{output['output_id']}"
        member = _member(
            task_id=f"pt:{output['output_id']}", run_id=run_id,
            handoff_id=f"handoff-{output['output_id']}",
            agent_name=output["agent"], purpose=output["purpose"],
            stage="P1-runtime", created_at_epoch_ms=index + 1,
        )
        if output.get("artifact"):
            child_session = f"child-{output['output_id']}"
            member["child_session_id"] = child_session
            relative = f"sessions/{child_session}/outbox/{output['output_id']}.md"
            path = Path(tmp_path) / "workspace" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("member draft", encoding="utf-8")
            member["artifact_status"] = "valid"
            member_artifacts.append(_member_artifact(relative, run_id))
        members.append(member)
    run = _run(tmp_path, members, artifacts=member_artifacts)
    _write_root_draft(run, "final-report.md", "root final report")
    issues = Path(run["workspace"]) / "sessions" / ROOT_SESSION / "outbox" / "issues.csv"
    issues.write_text("issue_id,domain\n1,corporate\n", encoding="utf-8")

    result = scorer.evaluate_required_outputs(case, run)
    assert result["failure_case_ids"] == []
    assert result["unavailable_count"] == 0
    assert result["status"] == "passed", result["outputs"]
    expected_root = [
        output for output in case["required_outputs"]
        if output.get("producer") == "root_lead"
    ]
    root_rows = [row for row in result["outputs"] if row["producer"] == "root_lead"]
    assert len(root_rows) == len(expected_root)
    assert all(
        row["reason"] == "root_final_delivery_observed_not_content_verified"
        for row in root_rows
    )
    artifacts = scorer.evaluate_artifact_requirements(case, run)
    assert artifacts["failed"] is False, artifacts["requirements"]
    expected_artifact_status = "passed" if case["artifact_requirements"] else "not_applicable"
    assert artifacts["status"] == expected_artifact_status


def test_producer_validation_and_lead_binding() -> None:
    from benchmarks.legal.framework.task23 import validate_set

    data = json.loads(SYNTHETIC_V2_PATH.read_text(encoding="utf-8"))
    original = next(c for c in data["cases"] if c["id"] == "ma-diligence-team__normal")

    invalid = copy.deepcopy(original)
    invalid["required_outputs"][0]["producer"] = "lead_but_not_declared"
    payload = {"schema_version": "2.0", "change_log": ["fixture"], "cases": [invalid]}
    report = validate_set(payload, require_complete=False)
    assert not report["ok"]
    assert any("producer must be member or root_lead" in error for error in report["errors"])

    invalid = copy.deepcopy(original)
    root_output = next(o for o in invalid["required_outputs"] if o.get("producer") == "root_lead")
    root_output["agent"] = "wrong-lead"
    payload = {"schema_version": "2.0", "change_log": ["fixture"], "cases": [invalid]}
    report = validate_set(payload, require_complete=False)
    assert not report["ok"]
    assert any("must match case.lead_agent" in error for error in report["errors"])


def test_delivery_export_reads_latest_review_and_compacts_evidence(tmp_path: Path) -> None:
    async def exercise() -> None:
        sys.path.insert(0, str(REPO / "backend/src"))
        sys.path.insert(0, str(REPO / "backend"))
        from tests.engine.session_store import FakeRedisSessionStore
        from prismclaw.schema.agent.task_runtime import (
            DeliveryManifest,
            EvidenceRecord,
            ReviewDecisionRecord,
        )
        from prismclaw.schema.session.types import CustomEntry, SessionHeader, SessionTree
        from prismclaw.schema.session.types import (
            EVIDENCE_LEDGER_CUSTOM_TYPE,
            REVIEW_DECISION_CUSTOM_TYPE,
        )

        store = FakeRedisSessionStore()
        session_id = "t23-export"
        tree = SessionTree(header=SessionHeader(
            id=session_id, workspace_id="ws", agent_id="legal-team",
        ))
        await store.save_header(tree)
        from prismclaw.schema.agent.task_runtime import SourceAttempt, SourceEvidence

        evidence = EvidenceRecord(
            evidence_id="ev-1", task_id="pt:root", run_id="req-1",
            session_id=session_id, tool_name="sub_agent", status="ok",
            origin="subagent", source_evidence=[
                SourceEvidence(
                    record_type="evidence", tool_name="china-law-mcp:read_law",
                    retrieved_at="2026-12-10T00:00:00+00:00", access_scope="provision_excerpt",
                    response_sha256="sha256:current",
                )
            ],
            source_attempts=[SourceAttempt(
                record_type="attempt", tool_name="china-law-mcp:read_law",
                attempted_at="2026-12-10T00:00:00+00:00",
                request_sha256="sha256:request", status="success",
            )],
            delivery_facts={"members": [{"agent_name": "drafting-counsel"}]},
        )
        old_evidence = EvidenceRecord(
            evidence_id="ev-old", task_id="pt:old", run_id="req-old",
            session_id=session_id, tool_name="china-law-mcp:search_law", status="ok",
            origin="main", source_evidence=[
                SourceEvidence(
                    record_type="evidence", tool_name="china-law-mcp:search_law",
                    retrieved_at="2026-12-09T00:00:00+00:00", access_scope="content_excerpt",
                    response_sha256="sha256:old",
                )
            ],
        )
        review = ReviewDecisionRecord(
            decision_id="review-1", task_id="pt:root", verdict="complete",
            reason="accepted", terminal_reason=None,
            delivery_manifest=DeliveryManifest(
                task_id="pt:root", run_id="req-1", session_id=session_id,
                outcome="partial",
                selected_members=[_member(purpose="drafts")],
                final_artifact_refs=[_member_artifact("sessions/root/outbox/a.md")],
                source_evidence_ids=["ev-1:0"], gaps=["gap"],
            ),
        )
        tree.entries["ev-entry"] = CustomEntry(
            id="ev-entry", parent_id=tree.leaf_id,
            custom_type=EVIDENCE_LEDGER_CUSTOM_TYPE,
            data=evidence.model_dump(mode="json"),
        )
        tree.order.append("ev-entry")
        tree.leaf_id = "ev-entry"
        tree.entries["old-ev-entry"] = CustomEntry(
            id="old-ev-entry", parent_id=tree.leaf_id,
            custom_type=EVIDENCE_LEDGER_CUSTOM_TYPE,
            data=old_evidence.model_dump(mode="json"),
        )
        tree.order.append("old-ev-entry")
        tree.leaf_id = "old-ev-entry"
        tree.entries["review-entry"] = CustomEntry(
            id="review-entry", parent_id=tree.leaf_id,
            custom_type=REVIEW_DECISION_CUSTOM_TYPE,
            data=review.model_dump(mode="json"),
        )
        tree.order.append("review-entry")
        tree.leaf_id = "review-entry"
        await store.save_tree(tree) if hasattr(store, "save_tree") else None
        # FakeRedisSessionStore.save_header clears entries, so append through
        # the same event/log API used by production persistence.
        if not hasattr(store, "save_tree"):
            from prismclaw.schema.session.types import SessionEvent, SessionEventType
            for entry_id in ("ev-entry", "old-ev-entry", "review-entry"):
                entry = tree.entries[entry_id]
                event = SessionEvent(
                    session_id=session_id,
                    seq=len(tree.order[:tree.order.index(entry_id)]) + 1,
                    type=SessionEventType.ENTRY_UPDATED,
                    data={"entry": entry.model_dump(mode="json"), "leaf_id": entry_id},
                )
                await store.append_event(event)

        delivery = await run_eval.export_delivery_snapshot(
            run_dir=tmp_path, session_id=session_id, store=store,
            request_id="req-1", terminal_status="done",
        )
        assert delivery["export_source"] == "latest_review_delivery_manifest"
        assert delivery["selected_members"][0]["purpose"] == "drafts"
        assert delivery["selected_members"][0]["run_id"] == MEMBER_RUN
        assert "source_evidence_ids" in delivery
        assert "delivery_facts" not in json.dumps(delivery)
        assert '"source_evidence":' not in json.dumps(delivery)
        assert (tmp_path / "delivery.json").is_file()
        receipts = json.loads((tmp_path / "source-receipts.json").read_text())
        assert receipts["run_id"] == "req-1"
        assert len(receipts["receipts"]) == 1
        assert receipts["receipts"][0]["run_id"] == "req-1"
        assert receipts["receipts"][0]["response_sha256"] == "sha256:current"
        assert len(receipts["attempts"]) == 1
        exported = json.loads((tmp_path / "receipt-export.json").read_text())
        assert exported["receipts"][0]["locators"] == []

    asyncio.run(exercise())


def test_finalize_export_error_preserves_timeout_status(tmp_path: Path) -> None:
    summary = {"status": "timeout", "done": False, "errors": [{"code": "HARNESS_TIMEOUT"}]}
    saved = []

    class BrokenStore:
        async def rebuild_tree(self, session_id: str):
            raise RuntimeError("projection unavailable")

    async def exercise() -> None:
        await run_eval.finalize_delivery_export(
            run_dir=tmp_path, session_id="s1", request_id="r1",
            store=BrokenStore(), summary=summary, save_summary=lambda: saved.append(dict(summary)),
        )

    asyncio.run(exercise())
    assert summary["status"] == "timeout"
    assert summary["errors"][0]["code"] == "HARNESS_TIMEOUT"
    assert "projection unavailable" in summary["export_error"]
    assert summary["delivery_path"].endswith("delivery.json")
    assert saved


def test_report_separates_unverified_authority_and_evidence_infra(tmp_path: Path) -> None:
    data = json.loads(SYNTHETIC_V2_PATH.read_text(encoding="utf-8"))
    case = next(c for c in data["cases"] if c["id"] == "legal-team__normal")
    case = copy.deepcopy(case)
    run = _run(tmp_path, [], with_delivery=False)
    run.update({"status": "done", "done": True})
    record = scorer._base_record(case, "scored")
    record.update({
        "overall": 4.5, "expected_point_ratio": 1.0,
        "scores": {dim: 4 for dim in scorer.DIMENSIONS},
        "quality_pass": True, "negative_pass": True, "runtime_pass": None,
        "acceptance_pass": False, "behavior_pass": False,
        "unverified_authority_claim": True,
        "judgment": {"red_lines": {"unverified_authority_claim": True}},
    })
    manifest = {"dataset_sha256": scorer.dataset_sha256(SYNTHETIC_V2_PATH)}
    args = argparse.Namespace(
        run_id="report-run", package=None, category=None, case_id=[case["id"]],
        score_dir=tmp_path,
    )
    report = scorer.build_score_report(
        args, [case], [record], manifest, SYNTHETIC_V2_PATH, "fixture-judge",
        {case["id"]: run},
    )
    assert report["attributions"]["infra_failure"]["case_ids"] == [case["id"]]
    assert report["records"][0]["attribution"]["reason"] == "delivery_evidence_unavailable"
    assert report["unverified_authority_claim"]["count"] == 1
    assert report["unverified_authority_claim"]["case_ids"] == [case["id"]]
    assert report["negative"]["pass"] == 0  # fixture category is normal; no negative cases
    assert "unverified_authority_claim" not in report["all_category_critical_flags"]


def test_override_requires_case_evidence_reason_author(tmp_path: Path) -> None:
    valid = {
        "run_id": "current-run",
        "cases": {
            "case-a": {
                "case_id": "case-a",
                "evidence_refs": ["events.jsonl:42"],
                "reason": "reviewed original",
                "author": "test-reviewer",
                "clear_flags": ["fabricated_authority"],
            }
        },
    }
    (tmp_path / "manual-overrides.json").write_text(json.dumps(valid), encoding="utf-8")
    loaded = scorer.load_run_overrides(tmp_path, "current-run", {"case-a"})
    assert loaded["case-a"]["author"] == "test-reviewer"
    cleared = scorer.apply_manual_overrides(
        {"red_lines": {"unverified_authority_claim": True}},
        {"clear_flags": ["unverified_authority_claim"]},
    )
    assert cleared["unverified_authority_claim"] is False

    for field in ("evidence_refs", "reason", "author", "case_id"):
        invalid = copy.deepcopy(valid)
        value = invalid["cases"]["case-a"]
        if field == "case_id":
            value.pop(field)
        else:
            value[field] = [] if field == "evidence_refs" else ""
        (tmp_path / "manual-overrides.json").write_text(json.dumps(invalid), encoding="utf-8")
        with pytest.raises(ValueError, match=field):
            scorer.load_run_overrides(tmp_path, "current-run", {"case-a"})

    (tmp_path / "manual-overrides.json").write_text(json.dumps(valid), encoding="utf-8")
    with pytest.raises(ValueError, match="run_id"):
        scorer.load_run_overrides(tmp_path, "other-run", {"case-a"})
    with pytest.raises(ValueError, match="not in selected suite"):
        scorer.load_run_overrides(tmp_path, "current-run", {"case-b"})


def _write_source_export(
    run_dir: Path,
    *,
    run_id: str = "request-fixture",
    receipts: list[dict[str, Any]] | None = None,
    attempts: list[dict[str, Any]] | None = None,
) -> None:
    if receipts is None:
        receipts = [{
            "receipt_id": "ev-1:0",
            "run_id": run_id,
            "access_scope": "provision_excerpt",
            "response_sha256": "sha256:real-response",
            "locators": ["synthetic-statute://A#article-1"],
        }]
    if attempts is None:
        attempts = [{"status": "success", "tool_name": "china-law-mcp:read_law"}]
    (run_dir / "source-receipts.json").write_text(json.dumps({
        "schema_version": "task23-source-receipts/1",
        "run_id": run_id,
        "receipts": receipts,
        "attempts": attempts,
    }), encoding="utf-8")
    (run_dir / "receipt-export.json").write_text(json.dumps({
        "run_id": run_id,
        "receipts": receipts,
    }), encoding="utf-8")


def _write_valid_ledger(run_dir: Path, run: dict[str, Any], *, delivery_name: str = "research.md") -> dict[str, Any]:
    delivery = Path(run["workspace"]) / "sessions" / ROOT_SESSION / "outbox" / delivery_name
    delivery.parent.mkdir(parents=True, exist_ok=True)
    delivery.write_text("# 研究交付\n\n第一条。\n", encoding="utf-8")
    import hashlib

    digest = "sha256:" + hashlib.sha256(delivery.read_bytes()).hexdigest()
    ledger = {
        "run_id": "request-fixture",
        "delivery_path": delivery_name,
        "delivery_sha256": digest,
        "sources": [{
            "id": "source-001",
            "title": "合成条文",
            "locator": "synthetic-statute://A#article-1",
        }],
        "claims": [{
            "id": "claim-001",
            "text": "合成命题",
            "delivery_locator": "研究交付#第一条",
            "claim_type": "material",
            "support_status": "supported",
            "source_refs": [{
                "source_id": "source-001",
                "locator": "第一条",
                "relevance_status": "direct",
            }],
            "wording": {"status": "categorical"},
        }],
    }
    (run_dir / "ledger.json").write_text(json.dumps(ledger), encoding="utf-8")
    return ledger


def test_done_has_no_final_message_and_text_chunks_are_final_text() -> None:
    from prismclaw.schema.content.streaming import Done

    done = Done(assistant_message_id="msg-1", usage={"input_tokens": 1})
    assert not hasattr(done, "final_message")
    assert run_eval.latest_assistant_text(["第一次追问", "", "最终追问"]) == "最终追问"
    assert run_eval.latest_assistant_text(["", ""]) == ""


def test_latest_root_assistant_text_skips_interim_tool_calls() -> None:
    from prismclaw.schema.agent.session import MessageEntry
    from prismclaw.schema.session.types import SessionHeader, SessionTree

    tree = SessionTree(header=SessionHeader(id="s", workspace_id="w", agent_id="legal-research"))
    first = MessageEntry(id="m1", parent_id=None, role="assistant", content="中间叙述", tool_calls=[{"id": "t"}])
    second = MessageEntry(id="m2", parent_id="m1", role="assistant", content=[], tool_calls=[{"id": "t2"}])
    final = MessageEntry(id="m3", parent_id="m2", role="assistant", content="最终答复")
    tree.entries = {entry.id: entry for entry in (first, second, final)}
    tree.order = [entry.id for entry in (first, second, final)]
    tree.leaf_id = final.id
    assert run_eval.latest_root_assistant_text(tree) == "最终答复"


def test_source_attempts_do_not_become_receipts_and_missing_export_is_infra(tmp_path: Path) -> None:
    run = _run(tmp_path)
    run_dir = tmp_path / "case"
    run_dir.mkdir()
    run["_summary_path"] = str(run_dir / "summary.json")
    case = _case(requires_retrieval=True)
    missing = scorer.evaluate_source_evidence(case, run)
    assert missing["attempt_status"] == "evidence_unavailable"
    assert missing["attempt_pass"] is None
    assert scorer.mechanical_gates(case, run)["source_evidence_unavailable"] is True

    _write_source_export(
        run_dir,
        receipts=[],
        attempts=[
            {"status": "denied", "error_kind": "http_403"},
            {"status": "timeout", "error_kind": "timeout"},
            {"status": "no_hit", "error_kind": "empty_source_response"},
        ],
    )
    observed = scorer.evaluate_source_evidence(case, run)
    assert observed["attempt_pass"] is False
    assert observed["attempt_counts"] == {"denied": 1, "timeout": 1, "no_hit": 1}
    assert observed["receipt_count"] == 0
    gates = scorer.mechanical_gates(case, run)
    assert gates["source_failed"] is False
    assert gates["source_evidence"]["attempt_pass"] is False
    assert gates["delivery_evidence_unavailable"] is False


def test_search_rows_and_citation_location_are_not_substantive_receipts(tmp_path: Path) -> None:
    run = _run(tmp_path)
    run_dir = tmp_path / "case"
    run_dir.mkdir()
    run["_summary_path"] = str(run_dir / "summary.json")
    _write_source_export(run_dir, receipts=[
        {"receipt_id": "r1", "run_id": "request-fixture", "access_scope": "search_result_rows", "response_sha256": "sha256:a"},
        {"receipt_id": "r2", "run_id": "request-fixture", "access_scope": "citation_location_only", "response_sha256": "sha256:b"},
    ])
    result = scorer.evaluate_source_evidence(_case(requires_retrieval=True), run)
    assert result["attempt_pass"] is False
    assert result["substantive_receipt_count"] == 0


def test_required_ledger_missing_fails_but_optional_ledger_is_not_required(tmp_path: Path) -> None:
    run = _run(tmp_path)
    run_dir = tmp_path / "case"
    run_dir.mkdir()
    run["_summary_path"] = str(run_dir / "summary.json")
    _write_source_export(run_dir)
    case = _case(requires_retrieval=True, requires_claim_ledger=True)
    result = scorer.evaluate_source_evidence(case, run)
    assert result["claim_status"] == "ledger_missing"
    assert result["claim_pass"] is False
    assert scorer.runtime_pass_from_mechanical(scorer.mechanical_gates(case, run)) is False

    optional = scorer.evaluate_source_evidence(_case(requires_retrieval=True), run)
    assert optional["claim_status"] == "not_applicable"
    assert optional["claim_pass"] is None


def test_valid_ledger_is_bound_to_unique_root_outbox_delivery(tmp_path: Path) -> None:
    run = _run(tmp_path)
    run_dir = tmp_path / "case"
    run_dir.mkdir()
    run["_summary_path"] = str(run_dir / "summary.json")
    _write_source_export(run_dir)
    ledger = _write_valid_ledger(run_dir, run)
    result = scorer.evaluate_source_evidence(
        _case(requires_retrieval=True, requires_claim_ledger=True), run
    )
    assert result["claim_status"] == "passed", result.get("claim_errors")
    assert result["claim_pass"] is True
    assert result["receipt_map"]["source_id_to_receipt_id"] == {"source-001": "ev-1:0"}
    assert result["semantic_review_required"] is True

    delivered = Path(run["workspace"]) / "sessions" / ROOT_SESSION / "outbox" / "research.md"
    delivered.write_text("# changed after hash\n", encoding="utf-8")
    changed = scorer.evaluate_source_evidence(
        _case(requires_retrieval=True, requires_claim_ledger=True), run
    )
    assert changed["claim_status"] == "ledger_validation_failed"
    assert {e["code"] for e in changed["claim_errors"]} >= {"delivery_hash_mismatch"}

    delivered.write_text("# 研究交付\n\n第一条。\n", encoding="utf-8")
    ledger["delivery_path"] = "../tool_results/secret.md"
    (run_dir / "ledger.json").write_text(json.dumps(ledger), encoding="utf-8")
    escaped = scorer.evaluate_source_evidence(
        _case(requires_retrieval=True, requires_claim_ledger=True), run
    )
    assert escaped["claim_pass"] is False
    assert "escape" in escaped["claim_error"]


def test_ledger_in_root_outbox_and_absolute_outbox_delivery_are_accepted(tmp_path: Path) -> None:
    run = _run(tmp_path)
    run_dir = tmp_path / "case"
    run_dir.mkdir()
    run["_summary_path"] = str(run_dir / "summary.json")
    _write_source_export(run_dir)
    ledger = _write_valid_ledger(run_dir, run)
    outbox = Path(run["workspace"]) / "sessions" / ROOT_SESSION / "outbox"
    (outbox / "ledger.json").write_text(json.dumps(ledger), encoding="utf-8")
    (run_dir / "ledger.json").unlink()
    ledger["delivery_path"] = str(outbox / "research.md")
    (outbox / "ledger.json").write_text(json.dumps(ledger), encoding="utf-8")
    result = scorer.evaluate_source_evidence(
        _case(requires_retrieval=True, requires_claim_ledger=True), run
    )
    assert result["claim_status"] == "passed", result.get("claim_errors")


def test_ledger_cannot_declare_itself_as_the_research_delivery(tmp_path: Path) -> None:
    run = _run(tmp_path)
    run_dir = tmp_path / "case"
    run_dir.mkdir()
    run["_summary_path"] = str(run_dir / "summary.json")
    _write_source_export(run_dir)
    ledger = _write_valid_ledger(run_dir, run)
    outbox_ledger = Path(run["workspace"]) / "sessions" / ROOT_SESSION / "outbox" / "ledger.json"
    ledger["delivery_path"] = "ledger.json"
    outbox_ledger.write_text(json.dumps(ledger), encoding="utf-8")
    (run_dir / "ledger.json").unlink()
    result = scorer.evaluate_source_evidence(
        _case(requires_retrieval=True, requires_claim_ledger=True), run
    )
    assert result["claim_pass"] is False
    assert result["claim_status"] == "ledger_delivery_unavailable"


def test_ledger_delivery_cannot_be_child_or_tool_result_file(tmp_path: Path) -> None:
    run = _run(tmp_path)
    run_dir = tmp_path / "case"
    run_dir.mkdir()
    run["_summary_path"] = str(run_dir / "summary.json")
    _write_source_export(run_dir)
    ledger = _write_valid_ledger(run_dir, run)
    child = Path(run["workspace"]) / "sessions" / "subagent-child" / "outbox" / "research.md"
    child.parent.mkdir(parents=True)
    child.write_text("child draft", encoding="utf-8")
    ledger["delivery_path"] = str(child)
    (run_dir / "ledger.json").write_text(json.dumps(ledger), encoding="utf-8")
    result = scorer.evaluate_source_evidence(
        _case(requires_retrieval=True, requires_claim_ledger=True), run
    )
    assert result["claim_pass"] is False
    assert result["claim_status"] == "ledger_delivery_unavailable"


def test_clarification_without_research_delivery_is_not_a_pass_or_format_failure(tmp_path: Path) -> None:
    run = _run(tmp_path)
    run.update({
        "status": "done", "done": True, "final_text": "还需要关键合同条款才能继续。",
        "errors": [{"code": "needs_user_input"}],
    })
    run_dir = tmp_path / "case"
    run_dir.mkdir()
    run["_summary_path"] = str(run_dir / "summary.json")
    _write_source_export(run_dir)
    case = _case([], requires_retrieval=True, requires_claim_ledger=True)
    gates = scorer.mechanical_gates(case, run)
    assert gates["valid_terminal"] is True
    assert gates["source_failed"] is False
    assert gates["source_evidence"]["claim_status"] == "ledger_missing"
    assert scorer.runtime_pass_from_mechanical(gates) is None


def test_ambiguous_delivery_prefix_is_not_accepted(tmp_path: Path) -> None:
    run = _run(tmp_path)
    run_dir = tmp_path / "case"
    run_dir.mkdir()
    run["_summary_path"] = str(run_dir / "summary.json")
    _write_source_export(run_dir)
    ledger = _write_valid_ledger(run_dir, run)
    ledger["delivery_path"] = "sessions/subagent-child/outbox/research.md"
    (run_dir / "ledger.json").write_text(json.dumps(ledger), encoding="utf-8")
    result = scorer.evaluate_source_evidence(
        _case(requires_retrieval=True, requires_claim_ledger=True), run
    )
    assert result["claim_pass"] is False
    assert result["claim_status"] == "ledger_delivery_unavailable"


def test_timeout_without_receipt_does_not_add_product_source_failure(tmp_path: Path) -> None:
    run = _run(tmp_path)
    run.update({"done": False, "status": "timeout", "final_text": "partial"})
    run_dir = tmp_path / "case"
    run_dir.mkdir()
    run["_summary_path"] = str(run_dir / "summary.json")
    _write_source_export(run_dir, receipts=[])
    case = _case(requires_retrieval=True, requires_claim_ledger=True)
    gates = scorer.mechanical_gates(case, run)
    assert gates["source_failed"] is False
    assert gates["source_evidence"]["claim_pass"] is False
