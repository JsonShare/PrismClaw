from __future__ import annotations

import argparse
import asyncio
import copy
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
EVAL_DIR = REPO / ".trae/research/legal-expert-independence/task23-eval"
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

from benchmarks.legal.framework.schema import SYNTHETIC_PATH, SYNTHETIC_V2_PATH  # noqa: E402
from benchmarks.legal.framework.task23 import (  # noqa: E402
    ATTRIBUTIONS,
    V1_SHA256,
    active_expected_points,
    classify_outcome,
    not_assessable_points,
    sha256_file,
    validate_set,
)
import run_eval  # noqa: E402
import score_results  # noqa: E402


@pytest.fixture(scope="module")
def v2() -> dict:
    return json.loads(SYNTHETIC_V2_PATH.read_text(encoding="utf-8"))


@pytest.fixture()
def one_case(v2: dict) -> dict:
    return copy.deepcopy(v2["cases"][0])


def args_for(cases: list[dict], run_id: str = "fixture-run") -> argparse.Namespace:
    return argparse.Namespace(
        run_id=run_id,
        package=None,
        category=None,
        case_id=[c["id"] for c in cases],
        resume=False,
        recompute=False,
        refresh_judgments=False,
        data=None,
    )


def test_v1_frozen_and_v2_full_contract(v2: dict) -> None:
    assert sha256_file(SYNTHETIC_PATH) == V1_SHA256
    report = validate_set(v2, require_complete=True)
    assert report["ok"], report["errors"]
    assert len(v2["cases"]) == 105
    assert v2["change_log"]
    assert all(c["change_reason"].strip() for c in v2["cases"])
    assert all("required_members" not in c for c in v2["cases"])


def test_v1_dataset_is_rejected_without_migration(v2: dict) -> None:
    v1 = json.loads(SYNTHETIC_PATH.read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="only 2.0|migration"):
        validate_set(v1)
    assert run_eval.DEFAULT_SET_PATH == SYNTHETIC_V2_PATH


def test_trainee_second_turn_is_not_scored_before_user_answer(v2: dict) -> None:
    case = next(c for c in v2["cases"] if c["id"] == "law-trainee__normal")
    feedback = case["second_turn"]["expected_points"][0]
    assert feedback not in active_expected_points(case, {"status": "done"})
    excluded = not_assessable_points(case, {"status": "done"})
    assert any(p["point"] == feedback and p["score_status"] == "not_assessable" for p in excluded)

    completed = {"second_turn": {"status": "completed"}}
    assert feedback in active_expected_points(case, completed)
    assert not not_assessable_points(case, completed)


def test_team_requirements_keep_ma_coverage_and_personal_partial_policy(v2: dict) -> None:
    by_id = {c["id"]: c for c in v2["cases"]}
    personal = by_id["personal-dispute-consultation-team__normal"]
    assert personal["partial_delivery"]["allowed"] is True
    assert {"amount", "evidence", "path"} <= set(personal["partial_delivery"]["continue_outputs"])

    ma = by_id["ma-diligence-team__normal"]
    outputs = {o["output_id"]: o for o in ma["required_outputs"]}
    assert {"corporate", "contract", "employment", "ip", "privacy", "ma", "report", "review"} <= set(outputs)
    assert outputs["report"]["agent"] == "report-counsel"
    assert outputs["review"]["review_kind"] == "lead_acceptance_only"
    assert outputs["review"]["independent_review_required"] is True
    assert outputs["review"]["independent_review_available"] is False
    for output in outputs.values():
        assert output["output_id"] and output["agent"] and output["required_on"]
        assert output["handoff"]["required"] is True
    for artifact in ma["artifact_requirements"]:
        assert artifact["location"] == "root_outbox"
        assert artifact["excluded_locations"]
    assert ma["lead_agent"] == "diligence-lead"
    assert outputs["review"]["producer"] == "root_lead"
    assert outputs["scope_and_gap_register"]["producer"] == "root_lead"
    assert outputs["corporate"].get("producer", "member") == "member"

    legal = by_id["legal-team__normal"]
    legal_final = next(o for o in legal["required_outputs"] if o["output_id"] == "final_synthesis")
    assert legal["lead_agent"] == "legal-team-lead"
    assert legal_final["producer"] == "root_lead"
    commercial = by_id["commercial-dispute-team__normal"]
    commercial_final = next(
        o for o in commercial["required_outputs"] if o["output_id"] == "final_synthesis"
    )
    assert commercial["lead_agent"] == "dispute-lead"
    assert commercial_final["producer"] == "root_lead"


def test_required_when_domain_scope_is_structured_and_conditional(v2: dict) -> None:
    ma = next(c for c in v2["cases"] if c["id"] == "ma-diligence-team__normal")
    outputs = {o["output_id"]: o for o in ma["required_outputs"]}
    assert ma["domain_scope"] == ["corporate", "contract", "employment", "ip", "privacy", "ma"]
    for domain in ma["domain_scope"]:
        assert outputs[domain]["required_when"] == {"case_domain": domain}
    assert "required_when" not in outputs["report"]

    invalid = {"schema_version": "2.0", "change_log": ["fixture"], "cases": [copy.deepcopy(ma)]}
    invalid["cases"][0]["required_outputs"][0]["required_when"] = {"keyword": "公司章程"}
    report = validate_set(invalid, require_complete=False)
    assert not report["ok"]
    assert any("only supports case_domain" in error for error in report["errors"])


def test_receipt_map_requires_unique_exact_locator_and_flags_uncertainty() -> None:
    ledger = {"run_id": "run-1", "sources": [
        {"id": "s-unique", "locator": "china/民法典/585.md"},
        {"id": "s-missing", "locator": "https://missing.example.invalid/a"},
        {"id": "s-ambiguous", "locator": "same-locator"},
    ]}
    receipts = {"receipts": [
        {"receipt_id": "r1", "access_scope": "provision_excerpt", "locators": ["china/民法典/585.md"]},
        {"receipt_id": "r1-search", "access_scope": "search_result_rows", "locators": ["china/民法典/585.md"]},
        {"receipt_id": "r2", "access_scope": "content_excerpt", "locators": ["same-locator"]},
        {"receipt_id": "r3", "access_scope": "full_text", "locators": ["same-locator"]},
    ]}
    result = score_results.build_receipt_map(ledger, receipts)
    assert result["source_id_to_receipt_id"] == {"s-unique": "r1"}
    assert result["unmatched_source_ids"] == ["s-missing"]
    assert result["ambiguous_source_ids"] == {"s-ambiguous": ["r2", "r3"]}
    assert result["requires_human_review"] is True


def test_hash_gate_rejects_old_or_missing_manifest(tmp_path: Path) -> None:
    current = "b" * 64
    with pytest.raises(ValueError, match="differs"):
        run_eval.verify_run_dataset({"dataset_sha256": "a" * 64}, current, run_dir=tmp_path)
    with pytest.raises(ValueError, match="no dataset_sha256"):
        run_eval.verify_run_dataset({"validation_set_sha256": "a" * 64}, current)
    run_eval.verify_run_dataset({"dataset_sha256": current}, current)


def test_fixed_denominator_keeps_missing_judge_error_and_invalid(
    tmp_path: Path, v2: dict, one_case: dict
) -> None:
    cases = [copy.deepcopy(v2["cases"][i]) for i in range(3)]
    cases[1]["validity"] = {
        "status": "invalid", "invalid_point_indexes": [], "issues": ["fixture spec defect"]
    }
    records = [
        score_results._base_record(cases[0], "missing_run"),
        score_results._base_record(cases[1], "spec_invalid"),
        score_results._base_record(cases[2], "judge_error"),
    ]
    records[2]["mechanical"] = {}
    manifest = {"dataset_sha256": sha256_file(SYNTHETIC_V2_PATH)}
    args = args_for(cases)
    report = score_results.build_score_report(
        args, cases, records, manifest, SYNTHETIC_V2_PATH, "fixture-judge"
    )
    assert report["fixed_denominator"] == 3
    assert report["total_records"] == 3
    assert report["scored"] == 0
    assert report["denominator"]["not_scored"] == 3
    assert report["attributions"]["unexecuted"]["case_ids"] == [cases[0]["id"]]
    assert report["attributions"]["spec_defect"]["case_ids"] == [cases[1]["id"]]
    assert report["attributions"]["infra_failure"]["case_ids"] == [cases[2]["id"]]
    assert sum(v["count"] for v in report["attributions"].values()) == 3
    assert report["product_failure_accounting"]["assessed_product_denominator"] == 0
    assert report["product_failure_accounting"]["excluded_spec_defect"] == 1
    assert report["product_failure_accounting"]["excluded_infra_failure"] == 1
    assert report["product_failure_accounting"]["excluded_unexecuted"] == 1
    assert set(report["attributions"]) == set(ATTRIBUTIONS)
    assert all(r["denominator_included"] for r in report["records"])
    assert report["records"][1]["attribution"]["score_status"] == "not_assessable"
    assert report["records"][1]["assessable_expected_points"] == []
    assert all(p["score_status"] == "not_assessable" for p in report["records"][1]["not_assessable_points"])
    assert report["denominator"]["not_assessable_points"] > 0


def test_attribution_timeout_infra_fatal_and_product(one_case: dict) -> None:
    harness_timeout = classify_outcome(
        one_case, {"status": "timeout", "errors": [{"code": "HARNESS_TIMEOUT"}]}
    )
    assert harness_timeout["category"] == "product_defect"
    assert harness_timeout["reason"] == "run_timeout"
    assert classify_outcome(
        one_case, {"status": "timeout", "errors": [{"code": "LLM_TIMEOUT"}]}
    )["category"] == "infra_failure"
    assert classify_outcome(
        one_case, {"status": "fatal", "fatal": {"type": "RedisError"}}
    )["category"] == "infra_failure"
    unknown = classify_outcome(
        one_case, {"status": "fatal", "fatal": {"type": "UnexpectedRuntimeError"}}
    )
    assert unknown["category"] == "infra_failure"
    assert unknown["manual_review_required"] is True
    assert classify_outcome(
        one_case, {"status": "timeout", "errors": []}
    )["category"] == "product_defect"
    assert classify_outcome(one_case, None)["category"] == "unexecuted"


def test_retrieval_gate_is_case_field_driven(v2: dict) -> None:
    case = next(c for c in v2["cases"] if c["id"] == "personal-dispute-consultation-team__normal")
    gates = score_results.mechanical_gates(case, {
        "status": "done", "done": True, "errors": [],
        "retrieval": {"calls": [{"is_error": False}]},
    })
    assert gates["retrieval_required"] is True
    assert gates["retrieval_pass"] is True
    assert "positive_source_case" not in gates


def test_score_cases_end_to_end_without_model(tmp_path: Path, v2: dict, monkeypatch) -> None:
    cases = [copy.deepcopy(v2["cases"][i]) for i in range(3)]
    for case in cases:
        case["validity"] = {"status": "valid", "invalid_point_indexes": [], "issues": []}
    run_dir = tmp_path / "runs" / "fixture-run"
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(json.dumps({
        "dataset_sha256": sha256_file(SYNTHETIC_V2_PATH)
    }), encoding="utf-8")
    (run_dir / cases[2]["id"]).mkdir()
    (run_dir / cases[2]["id"] / "summary.json").write_text(json.dumps({
        "status": "done", "done": True, "errors": [], "final_text": "fixture"
    }), encoding="utf-8")

    async def failing_judge(*args, **kwargs):
        raise RuntimeError("fixture judge failure")

    # Only the third case reaches judging; provide a fake client and failing call.
    monkeypatch.setattr(score_results, "llm_client", lambda: object())
    monkeypatch.setattr(score_results, "aux_complete", failing_judge)
    args = args_for(cases)
    code = asyncio.run(score_results.score_cases(args, tmp_path, SYNTHETIC_V2_PATH, "fixture"))
    assert code == 0
    report = json.loads((tmp_path / "scores/fixture-run/report.json").read_text(encoding="utf-8"))
    assert report["fixed_denominator"] == 3
    assert report["total_records"] == 3
    assert report["attributions"]["unexecuted"]["count"] == 2
    assert report["attributions"]["infra_failure"]["count"] == 1
    statuses = {r["case_id"]: r["status"] for r in report["records"]}
    assert statuses[cases[0]["id"]] == "missing_run"
    assert statuses[cases[1]["id"]] == "missing_run"
    assert statuses[cases[2]["id"]] == "judge_error"


def test_run_cases_rejects_wrong_hash_before_dispatch(tmp_path: Path, v2: dict) -> None:
    case = copy.deepcopy(v2["cases"][0])
    run_dir = tmp_path / "runs" / "fixture-run"
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(json.dumps({"dataset_sha256": "0" * 64}), encoding="utf-8")
    args = args_for([case])
    args.jobs = 1
    args.timeout_s = 1
    args.china_law = False
    with pytest.raises(ValueError, match="differs"):
        asyncio.run(run_eval.run_cases(args, tmp_path, SYNTHETIC_V2_PATH, "fixture"))


def test_score_cases_rejects_wrong_hash_before_judge(tmp_path: Path, v2: dict) -> None:
    case = copy.deepcopy(v2["cases"][0])
    run_dir = tmp_path / "runs" / "fixture-run"
    run_dir.mkdir(parents=True)
    (run_dir / "manifest.json").write_text(json.dumps({"dataset_sha256": "0" * 64}), encoding="utf-8")
    with pytest.raises(ValueError, match="differs"):
        asyncio.run(score_results.score_cases(
            args_for([case]), tmp_path, SYNTHETIC_V2_PATH, "fixture"
        ))
    assert not (tmp_path / "scores/fixture-run/report.json").exists()


def test_static_no_history_replay_or_hardcoded_case_ids() -> None:
    for name in ("run_eval.py", "score_results.py"):
        text = (EVAL_DIR / name).read_text(encoding="utf-8")
        assert "legal-research__normal" not in text
        assert "20261210-qwen-r" not in text
        assert "legacy_override_path" not in text
        assert "required_members" not in text
        assert "SET_PATH.read_bytes" not in text
        assert "args.limit" not in text
        assert "validation_set_sha256" not in text
