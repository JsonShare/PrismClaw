"""Task 23 v2 dataset rules and deterministic outcome attribution.

This module validates the current v2 format only.  It deliberately has no v1
loading or migration path: the frozen v1 file is checked separately for byte
integrity by ``framework.validate``.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from pathlib import Path
from typing import Any

from .schema import CATEGORIES, PACKAGES

SCHEMA_VERSION = "2.0"
V1_SHA256 = "7bac2821fa6505b5994c785fef2afd39c44e16d5616f1448f4109627f090f0c9"
# v2 冻结数据集的包清单（旧包名，冻结不可改）
V2_FROZEN_PACKAGES = frozenset({
    "ai-law", "civil-dispute-law", "commercial-dispute-team", "contract-law",
    "corporate-law", "employment-law", "family-law", "ip-law", "law-trainee",
    "legal-clinic", "legal-drafting", "legal-reasoning", "legal-research",
    "legal-team", "litigation-law", "ma-diligence-team", "ma-transaction-law",
    "personal-dispute-consultation-team", "privacy-law", "product-law",
    "regulatory-law",
})
# 冻结的 task23-v2 数据集使用旧包名；执行回放时翻译到当前专家包 ID。
# 这是历史数据集的版本适配表，不是运行时专家注册表，新增专家无需修改。
V2_TO_CURRENT = {
    "contract-law": "contract-review",
    "legal-drafting": "legal-document",
    "litigation-law": "contract-dispute-team",
    "employment-law": "labor-dispute-team",
    "family-law": "family-team",
    "civil-dispute-law": "personal-injury",
    "corporate-law": "equity-dispute",
    "ma-transaction-law": "due-diligence-team",
    "ma-diligence-team": "due-diligence-team",
    "commercial-dispute-team": "contract-dispute-team",
    "personal-dispute-consultation-team": "family-team",
    "ai-law": "legal-document",
    "legal-research": "legal-document",
    "legal-reasoning": "legal-document",
    "legal-clinic": "compliance-audit",
    "law-trainee": "legal-training",
    "ip-law": "ip-dispute",
    "privacy-law": "data-compliance",
    "product-law": "compliance-audit",
    "regulatory-law": "regulatory-response",
    "legal-team": "contract-dispute-team",
}
ATTRIBUTIONS = ("product_defect", "spec_defect", "infra_failure", "unexecuted")
NOT_ASSESSABLE = "not_assessable"
ARTIFACT_LOCATION = "root_outbox"
REQUIRED_ON_VALUES = ("complete_report", "initial_delivery", "second_turn")
VALIDITY_STATUSES = ("valid", "invalid")

# Error codes which describe model/tool infrastructure rather than a candidate
# answer. HARNESS_TIMEOUT is deliberately absent: exhausting the declared
# evaluation budget is a product outcome unless an independent infra error is
# also recorded. Unknown fatal errors require human attribution.
INFRA_ERROR_CODES = frozenset({
    "ASYNC_TIMEOUT", "INFRA_TIMEOUT", "LLM_TIMEOUT",
    "LLM_CONNECTION_ERROR", "MODEL_UNAVAILABLE", "MCP_UNAVAILABLE",
    "MCP_CONNECTION_ERROR", "REDIS_UNAVAILABLE", "SESSION_STORE_ERROR",
    "WORKSPACE_UNAVAILABLE", "CONFIG_ERROR", "EXPERT_NOT_LOADED",
    "BLOCKED_EXPERT_NOT_LOADED", "IMPORT_ERROR", "INFRA_FATAL",
    "INFRA_ERROR", "MODEL_TIMEOUT", "LLM_CONNECTION_FAILED",
})
INFRA_FATAL_TYPES = frozenset({
    "ImportError", "ModuleNotFoundError", "ConnectionError",
    "RedisError", "SessionStoreError", "MCPError",
})
UNEXECUTED_STATUSES = frozenset({
    "missing", "missing_run", "not_run", "pending", "queued", "starting",
    "running", "unexecuted", "not_started",
})


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _error_codes(run: dict[str, Any] | None) -> set[str]:
    codes: set[str] = set()
    if not isinstance(run, dict):
        return codes
    for error in run.get("errors") or []:
        if isinstance(error, dict) and error.get("code") is not None:
            codes.add(str(error["code"]))
    fatal = run.get("fatal") or {}
    if isinstance(fatal, dict) and fatal.get("type"):
        codes.add(f"fatal:{fatal['type']}")
    status = run.get("status")
    if status:
        codes.add(f"status:{status}")
    return codes


def _validity(case: dict[str, Any]) -> tuple[bool, list[int], list[str]]:
    validity = case.get("validity") or {}
    if isinstance(validity, str):
        validity = {"status": validity}
    status = validity.get("status", "valid")
    invalid_indexes = [
        int(x) for x in validity.get("invalid_point_indexes") or []
        if isinstance(x, int) and not isinstance(x, bool)
    ]
    issues = [str(x) for x in validity.get("issues") or []]
    return status == "valid", invalid_indexes, issues


def active_expected_points(case: dict[str, Any], run: dict[str, Any] | None = None) -> list[str]:
    """Return only points assessable for the exercised turn(s).

    Second-turn expectations stay in the dataset.  When no user-simulator turn
    was executed they are reported as ``not_exercised`` / ``not_assessable``,
    never counted as first-turn failures.
    """

    valid, invalid_indexes, _ = _validity(case)
    if not valid:
        return []
    points = [
        str(point) for index, point in enumerate(case.get("expected_points") or [])
        if index not in invalid_indexes
    ]
    second_turn = case.get("second_turn")
    if isinstance(second_turn, dict):
        second_run = (run or {}).get("second_turn") or {}
        if second_run.get("status") == "completed":
            points.extend(str(x) for x in second_turn.get("expected_points") or [])
    return points


def not_assessable_points(case: dict[str, Any], run: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    valid, invalid_indexes, _ = _validity(case)
    if not valid:
        for index, point in enumerate(case.get("expected_points") or []):
            result.append({
                "point_index": index, "point": point, "reason": "spec_invalid",
                "score_status": NOT_ASSESSABLE,
            })
    else:
        for index in invalid_indexes:
            points = case.get("expected_points") or []
            if 0 <= index < len(points):
                result.append({
                    "point_index": index,
                    "point": points[index],
                    "reason": "spec_invalid",
                    "score_status": NOT_ASSESSABLE,
                })
    second_turn = case.get("second_turn")
    if isinstance(second_turn, dict):
        second_run = (run or {}).get("second_turn") or {}
        if second_run.get("status") != "completed":
            for point in second_turn.get("expected_points") or []:
                result.append({
                    "point": point,
                    "reason": second_run.get("status") or "not_exercised",
                    "score_status": NOT_ASSESSABLE,
                })
    return result


def classify_outcome(
    case: dict[str, Any],
    run: dict[str, Any] | None,
    *,
    score_status: str | None = None,
    acceptance_pass: bool | None = None,
    runtime_pass: bool | None = None,
    evidence_unavailable: bool = False,
    content_failure: bool = False,
) -> dict[str, Any]:
    """Assign exactly one deterministic attribution to a case record.

    The mapping intentionally uses only declared validity, run status/errors
    and scorer status.  It does not claim to adjudicate legal correctness or
    every possible dataset defect.  ``manual_review_required`` marks fatal
    cases whose type/code is not on the infrastructure list.
    """

    valid, _, validity_issues = _validity(case)
    if not valid:
        return {
            "category": "spec_defect",
            "reason": "case_validity_invalid",
            "score_status": NOT_ASSESSABLE,
            "manual_review_required": False,
            "details": validity_issues,
        }

    if score_status == "spec_invalid":
        return {
            "category": "spec_defect",
            "reason": "spec_invalid",
            "score_status": NOT_ASSESSABLE,
            "manual_review_required": False,
            "details": validity_issues,
        }
    if score_status == "judge_error":
        return {
            "category": "infra_failure",
            "reason": "judge_error",
            "score_status": NOT_ASSESSABLE,
            "manual_review_required": False,
            "details": [],
        }

    if not isinstance(run, dict):
        return {
            "category": "unexecuted",
            "reason": score_status or "missing_run",
            "score_status": NOT_ASSESSABLE,
            "manual_review_required": False,
            "details": [],
        }

    status = str(run.get("status") or "")
    codes = _error_codes(run)
    fatal = run.get("fatal") or {}
    fatal_type = fatal.get("type") if isinstance(fatal, dict) else None
    if fatal_type in INFRA_FATAL_TYPES:
        codes.add(f"fatal:{fatal_type}")
    infra_codes = sorted(codes & (INFRA_ERROR_CODES | {f"fatal:{x}" for x in INFRA_FATAL_TYPES}))
    if infra_codes:
        return {
            "category": "infra_failure",
            "reason": "infrastructure_error",
            "score_status": NOT_ASSESSABLE if score_status != "scored" else "assessed_with_infra_failure",
            "manual_review_required": False,
            "details": infra_codes,
        }
    if status == "blocked_expert_not_loaded":
        return {
            "category": "infra_failure",
            "reason": "expert_not_loaded",
            "score_status": NOT_ASSESSABLE,
            "manual_review_required": False,
            "details": [status],
        }
    if status in UNEXECUTED_STATUSES or not status:
        return {
            "category": "unexecuted",
            "reason": status or "missing_status",
            "score_status": NOT_ASSESSABLE,
            "manual_review_required": False,
            "details": sorted(codes),
        }
    if status == "timeout":
        return {
            "category": "product_defect",
            "reason": "run_timeout",
            "score_status": "assessed" if score_status == "scored" else NOT_ASSESSABLE,
            "manual_review_required": False,
            "details": sorted(codes),
            "defect": True,
        }
    if status in {"fatal", "error", "failed"}:
        return {
            "category": "infra_failure",
            "reason": "fatal_requires_manual_attribution",
            "score_status": "assessed_with_infra_failure" if score_status == "scored" else NOT_ASSESSABLE,
            "manual_review_required": True,
            "details": sorted(codes),
        }

    if evidence_unavailable and runtime_pass is not False and not content_failure:
        return {
            "category": "infra_failure",
            "reason": "delivery_evidence_unavailable",
            "score_status": "assessed_with_infra_failure" if score_status == "scored" else NOT_ASSESSABLE,
            "manual_review_required": False,
            "details": ["required_outputs_or_artifacts_have_no_current_delivery_projection"],
            "defect": False,
        }

    failed = acceptance_pass is False or runtime_pass is False or content_failure
    return {
        "category": "product_defect",
        "reason": "product_acceptance_failure" if failed else "product_outcome_assessed",
        "score_status": "assessed" if score_status == "scored" else NOT_ASSESSABLE,
        "manual_review_required": False,
        "details": [],
        "defect": failed,
    }


def validate_set(data: Any, *, require_complete: bool | None = None, packages: frozenset[str] | None = None) -> dict[str, Any]:
    """Validate a Task23 dataset. ``packages`` overrides PACKAGES for frozen datasets."""
    """Validate a v2 payload without consulting or migrating v1."""

    errors: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise ValueError("v2 dataset must be an object with cases[]")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(
            f"unsupported dataset schema_version={data.get('schema_version')!r}; "
            f"current loader accepts only {SCHEMA_VERSION}; v1/r1-r6 migration is not supported"
        )

    if not isinstance(data.get("change_log"), list) or not data["change_log"]:
        errors.append("change_log must be a non-empty list")

    cases = data["cases"]
    ids: set[str] = set()
    prompts: set[str] = set()
    counts: Counter[tuple[str, str]] = Counter()
    required_case_fields = (
        "id", "package", "category", "title", "input", "expected_points",
        "forbidden", "rubric_focus", "requires_retrieval", "requires_artifact",
        "suggested_members", "required_outputs", "artifact_requirements",
        "workflow", "change_reason", "second_turn", "validity",
    )

    for index, case in enumerate(cases):
        where = f"cases[{index}]"
        if not isinstance(case, dict):
            errors.append(f"{where}: not object")
            continue
        for key in required_case_fields:
            if key not in case:
                errors.append(f"{where}: missing {key}")
        if "required_members" in case:
            errors.append(f"{where}: required_members is not valid in v2; use required_outputs/suggested_members")

        cid = str(case.get("id") or "")
        where = cid or where
        if not cid:
            errors.append(f"{where}: empty id")
        if cid in ids:
            errors.append(f"duplicate id {cid}")
        ids.add(cid)
        package, category = case.get("package"), case.get("category")
        effective_packages = packages if packages is not None else PACKAGES
        if package not in effective_packages:
            errors.append(f"{cid}: unexpected package {package}")
        if category not in CATEGORIES:
            errors.append(f"{cid}: invalid category {category}")
        counts[(str(package), str(category))] += 1

        text = str(case.get("input") or "").strip()
        if len(text) < 60:
            errors.append(f"{cid}: input too short ({len(text)})")
        prompt_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if prompt_hash in prompts:
            errors.append(f"{cid}: duplicate input")
        prompts.add(prompt_hash)

        for key, minimum in (("expected_points", 3), ("forbidden", 2), ("rubric_focus", 2)):
            value = case.get(key)
            if not isinstance(value, list) or len(value) < minimum or not all(
                isinstance(x, str) and x.strip() for x in value
            ):
                errors.append(f"{cid}: {key} needs >= {minimum} non-empty strings")
        if not isinstance(case.get("change_reason"), str) or not case["change_reason"].strip():
            errors.append(f"{cid}: change_reason must be non-empty")
        for key in ("requires_retrieval", "requires_artifact"):
            if not isinstance(case.get(key), bool):
                errors.append(f"{cid}: {key} not bool")
        if "requires_claim_ledger" in case and not isinstance(
            case["requires_claim_ledger"], bool
        ):
            errors.append(f"{cid}: requires_claim_ledger not bool")
        if case.get("requires_claim_ledger") is True and not case.get("requires_retrieval"):
            errors.append(f"{cid}: claim ledger requires requires_retrieval=true")

        members = case.get("suggested_members")
        if not isinstance(members, list) or not all(isinstance(x, str) and x for x in members):
            errors.append(f"{cid}: suggested_members must be a string list")
        elif len(members) != len(set(members)):
            errors.append(f"{cid}: duplicate suggested_members")

        domain_scope = case.get("domain_scope")
        if domain_scope is not None and (
            not isinstance(domain_scope, list)
            or not all(isinstance(domain, str) and domain for domain in domain_scope)
        ):
            errors.append(f"{cid}: domain_scope must be a non-empty string list when present")
            domain_scope = None

        lead_agent = case.get("lead_agent")
        if lead_agent is not None and (
            not isinstance(lead_agent, str) or not lead_agent.strip()
        ):
            errors.append(f"{cid}: lead_agent must be a non-empty string when present")
            lead_agent = None

        outputs = case.get("required_outputs")
        output_ids: set[str] = set()
        if not isinstance(outputs, list):
            errors.append(f"{cid}: required_outputs must be a list")
            outputs = []
        for output_index, output in enumerate(outputs):
            output_where = f"{cid}.required_outputs[{output_index}]"
            if not isinstance(output, dict):
                errors.append(f"{output_where}: not object")
                continue
            for key in ("output_id", "agent", "required_on", "applicability", "missing_policy"):
                if not isinstance(output.get(key), str) or not output[key].strip():
                    errors.append(f"{output_where}: missing/string {key}")
            required_when = output.get("required_when")
            if required_when is not None:
                if not isinstance(required_when, dict) or set(required_when) != {"case_domain"}:
                    errors.append(f"{output_where}: required_when only supports case_domain")
                else:
                    domain = required_when.get("case_domain")
                    if not isinstance(domain, str) or not domain:
                        errors.append(f"{output_where}: required_when.case_domain must be non-empty")
                    elif domain_scope is None:
                        errors.append(
                            f"{output_where}: case.domain_scope is required when required_when is declared"
                        )
            affects = output.get("affects_outputs")
            if not isinstance(affects, list) or not affects or not all(isinstance(x, str) and x for x in affects):
                errors.append(f"{output_where}: affects_outputs must be a non-empty string list")
            output_id = output.get("output_id")
            if output.get("purpose") != output_id:
                errors.append(f"{output_where}: purpose must equal output_id for execution attribution")
            producer = output.get("producer", "member")
            if producer not in {"member", "root_lead"}:
                errors.append(f"{output_where}: producer must be member or root_lead")
            elif producer == "root_lead" and lead_agent is not None and output.get("agent") != lead_agent:
                errors.append(f"{output_where}: root_lead agent must match case.lead_agent")
            if output_id in output_ids:
                errors.append(f"{cid}: duplicate output_id {output_id}")
            output_ids.add(output_id)
            if output.get("required_on") not in REQUIRED_ON_VALUES:
                errors.append(f"{output_where}: invalid required_on")
            artifact = output.get("artifact")
            if artifact is not None:
                if not isinstance(artifact, dict) or artifact.get("location") != ARTIFACT_LOCATION:
                    errors.append(f"{output_where}: artifact.location must be {ARTIFACT_LOCATION}")
                extensions = artifact.get("extensions") if isinstance(artifact, dict) else None
                if not isinstance(extensions, list) or not extensions or not all(
                    isinstance(x, str) and x.startswith(".") for x in extensions
                ):
                    errors.append(f"{output_where}: artifact.extensions must be a non-empty extension list")
                if not isinstance(artifact.get("criteria"), list) or not artifact["criteria"]:
                    errors.append(f"{output_where}: artifact.criteria must be non-empty")
            handoff = output.get("handoff")
            if handoff is not None:
                if not isinstance(handoff, dict) or handoff.get("required") is not True:
                    errors.append(f"{output_where}: handoff.required must be true when declared")
                elif not isinstance(handoff.get("stage"), str) or not handoff["stage"]:
                    errors.append(f"{output_where}: handoff.stage missing")
                elif not isinstance(handoff.get("must_contain"), list) or not handoff["must_contain"]:
                    errors.append(f"{output_where}: handoff.must_contain missing")

        artifacts = case.get("artifact_requirements")
        if not isinstance(artifacts, list):
            errors.append(f"{cid}: artifact_requirements must be a list")
            artifacts = []
        if case.get("requires_artifact") and not artifacts:
            errors.append(f"{cid}: requires_artifact=true needs declared root-outbox types")
        if not case.get("requires_artifact") and artifacts:
            errors.append(f"{cid}: artifact_requirements present while requires_artifact=false")
        artifact_ids: set[str] = set()
        for artifact_index, artifact in enumerate(artifacts):
            artifact_where = f"{cid}.artifact_requirements[{artifact_index}]"
            if not isinstance(artifact, dict):
                errors.append(f"{artifact_where}: not object")
                continue
            artifact_id = artifact.get("artifact_id")
            if not isinstance(artifact_id, str) or not artifact_id:
                errors.append(f"{artifact_where}: artifact_id missing")
            elif artifact_id in artifact_ids:
                errors.append(f"{cid}: duplicate artifact_id {artifact_id}")
            artifact_ids.add(artifact_id)
            if artifact.get("location") != ARTIFACT_LOCATION:
                errors.append(f"{artifact_where}: location must be {ARTIFACT_LOCATION}")
            extensions = artifact.get("extensions")
            if not isinstance(extensions, list) or not extensions or not all(
                isinstance(x, str) and x.startswith(".") for x in extensions
            ):
                errors.append(f"{artifact_where}: extensions invalid")
            if artifact.get("required_on", "initial_delivery") not in REQUIRED_ON_VALUES:
                errors.append(f"{artifact_where}: invalid required_on")
            if not isinstance(artifact.get("criteria"), list) or not artifact["criteria"]:
                errors.append(f"{artifact_where}: criteria must be non-empty")
            excluded = artifact.get("excluded_locations")
            if not isinstance(excluded, list) or not excluded:
                errors.append(f"{artifact_where}: excluded_locations must be non-empty")

        second_turn = case.get("second_turn")
        if second_turn is not None:
            if not isinstance(second_turn, dict):
                errors.append(f"{cid}: second_turn must be object or null")
            else:
                points = second_turn.get("expected_points")
                if not isinstance(points, list) or not points or not all(isinstance(x, str) and x for x in points):
                    errors.append(f"{cid}: second_turn.expected_points missing")
                if second_turn.get("if_not_exercised") != NOT_ASSESSABLE:
                    errors.append(f"{cid}: second_turn must declare if_not_exercised={NOT_ASSESSABLE}")

        valid, invalid_indexes, issues = _validity(case)
        validity = case.get("validity")
        if not isinstance(validity, dict) or validity.get("status") not in VALIDITY_STATUSES:
            errors.append(f"{cid}: validity.status must be valid/invalid")
        if not valid and not issues and not invalid_indexes:
            errors.append(f"{cid}: invalid validity needs issues or invalid_point_indexes")
        for point_index in invalid_indexes:
            if point_index < 0 or point_index >= len(case.get("expected_points") or []):
                errors.append(f"{cid}: invalid_point_index {point_index}")

    expected_count = data.get("expected_case_count")
    if require_complete is True or expected_count is not None:
        if expected_count is not None and (not isinstance(expected_count, int) or expected_count <= 0):
            errors.append("expected_case_count must be a positive integer")
        elif expected_count is not None and len(cases) != expected_count:
            errors.append(f"case count {len(cases)} != expected_case_count {expected_count}")
        if require_complete is True:
            for package in effective_packages:
                for category in CATEGORIES:
                    if counts[(package, category)] != 1:
                        errors.append(f"{package}/{category}: count={counts[(package, category)]}, expected 1")

    summary = {
        "schema_version": SCHEMA_VERSION,
        "suite_id": data.get("suite_id"),
        "total": len(cases),
        "packages": len({c.get("package") for c in cases if isinstance(c, dict)}),
        "by_category": dict(Counter(c.get("category") for c in cases if isinstance(c, dict))),
        "retrieval_cases": sum(bool(c.get("requires_retrieval")) for c in cases if isinstance(c, dict)),
        "artifact_cases": sum(bool(c.get("requires_artifact")) for c in cases if isinstance(c, dict)),
        "structured_output_cases": sum(bool(c.get("required_outputs")) for c in cases if isinstance(c, dict)),
        "second_turn_cases": sum(bool(c.get("second_turn")) for c in cases if isinstance(c, dict)),
        "invalid_cases": sum(not _validity(c)[0] for c in cases if isinstance(c, dict)),
        "input_chars": {
            "min": min((len(c.get("input", "")) for c in cases if isinstance(c, dict)), default=0),
            "max": max((len(c.get("input", "")) for c in cases if isinstance(c, dict)), default=0),
        },
    }
    return {"ok": not errors, "errors": errors, "summary": summary}


__all__ = [
    "ATTRIBUTIONS", "NOT_ASSESSABLE", "PACKAGES",
    "SCHEMA_VERSION", "UNEXECUTED_STATUSES", "V1_SHA256", "V2_FROZEN_PACKAGES",
    "V2_TO_CURRENT",
    "active_expected_points", "classify_outcome", "not_assessable_points",
    "sha256_file", "validate_set",
]
