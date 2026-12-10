#!/usr/bin/env python3
"""Validate one M&A diligence handoff's structure and reference integrity.

Usage:
    python scripts/validate_handoff.py handoff.json
    python scripts/validate_handoff.py handoff.yaml --json
    python scripts/validate_handoff.py --self-test

Only structure is checked. The script does not verify file citations, source
authenticity, legal correctness, risk severity or whether a member really ran.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

AGENTS = {
    "diligence-lead",
    "corporate-counsel",
    "ma-counsel",
    "contract-counsel",
    "employment-counsel",
    "ip-counsel",
    "privacy-counsel",
    "regulatory-counsel",
    "research-counsel",
    "report-counsel",
}
REQUIRED_ARRAYS = (
    "confirmed_facts",
    "assumptions",
    "missing_facts_or_files",
    "issues",
    "claims",
    "evidence",
    "sources",
    "analysis",
    "risks",
    "options",
    "actions",
    "unverified_items",
    "attorney_review_items",
    "conflicts_or_disagreements",
    "next_stage_questions",
)
REQUIRED_STRINGS = (
    "schema_version",
    "handoff_id",
    "task_id",
    "from_agent",
    "to_agent",
    "status",
    "task_goal",
    "workflow",
    "stage",
)
STATUSES = {"in_progress", "completed", "needs_input", "partial", "failed", "returned"}
MEMBER_STATUSES = {"not_run", "completed", "timeout", "empty_response", "truncated", "failed"}
RETRIEVAL_STATUSES = {"not_attempted", "unavailable", "no_verified_results", "partial", "verified"}
RISK_LEVELS = {"阻断", "高", "中", "低", "待核实"}


def load_document(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    try:
        import yaml  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise ValueError("YAML input requires PyYAML; use JSON or install PyYAML") from exc
    return yaml.safe_load(text)


def _source_id(source: dict[str, Any]) -> str | None:
    for key in ("source_id", "sourceId", "id"):
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _claim_refs(claim: dict[str, Any]) -> list[str]:
    refs: list[str] = []
    for key in ("source_ids", "sourceIds"):
        value = claim.get(key)
        if isinstance(value, list):
            refs.extend(str(item) for item in value if isinstance(item, (str, int)))
        elif isinstance(value, (str, int)):
            refs.append(str(value))
    for key in ("source_id", "sourceId"):
        value = claim.get(key)
        if isinstance(value, (str, int)):
            refs.append(str(value))
    citations = claim.get("citations", claim.get("sources"))
    if isinstance(citations, list):
        for citation in citations:
            if isinstance(citation, dict):
                ref = _source_id(citation)
                if ref:
                    refs.append(ref)
            elif isinstance(citation, (str, int)):
                refs.append(str(citation))
    return refs


def validate_handoff(data: Any) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []

    def add(path: str, message: str) -> None:
        errors.append({"path": path, "message": message})

    if not isinstance(data, dict):
        return [{"path": "$", "message": "handoff must be an object"}]

    for key in REQUIRED_STRINGS:
        if key not in data:
            add(f"$.{key}", "required field is missing")
        elif not isinstance(data[key], str):
            add(f"$.{key}", "value must be a string")
        elif key in {"handoff_id", "task_id", "from_agent", "to_agent", "status"} and not data[key].strip():
            add(f"$.{key}", "value must not be blank")

    if data.get("schema_version") != "1.0":
        add("$.schema_version", "must be '1.0'")
    for key in ("from_agent", "to_agent"):
        if data.get(key) not in AGENTS:
            add(f"$.{key}", f"must be one of {sorted(AGENTS)}")
    if data.get("from_agent") == data.get("to_agent"):
        add("$.to_agent", "handoff must be between two distinct registered agents")
    if data.get("status") not in STATUSES:
        add("$.status", f"must be one of {sorted(STATUSES)}")

    for key in REQUIRED_ARRAYS:
        if key in data and not isinstance(data[key], list):
            add(f"$.{key}", "value must be an array")

    snapshot = data.get("dataroom_snapshot")
    if snapshot is not None and not isinstance(snapshot, dict):
        add("$.dataroom_snapshot", "value must be an object when provided")
    elif isinstance(snapshot, dict):
        for key in ("version", "cutoff", "root"):
            if not isinstance(snapshot.get(key), str):
                add(f"$.dataroom_snapshot.{key}", "must be a string")
        for key in ("indexed_files", "reviewed_files"):
            value = snapshot.get(key)
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                add(f"$.dataroom_snapshot.{key}", "must be a non-negative integer or null")
        if (
            isinstance(snapshot.get("indexed_files"), int)
            and isinstance(snapshot.get("reviewed_files"), int)
            and snapshot["reviewed_files"] > snapshot["indexed_files"]
        ):
            add("$.dataroom_snapshot.reviewed_files", "cannot exceed indexed_files")

    execution = data.get("execution")
    if not isinstance(execution, dict):
        add("$.execution", "required object is missing")
    else:
        if execution.get("member_status") not in MEMBER_STATUSES:
            add("$.execution.member_status", f"must be one of {sorted(MEMBER_STATUSES)}")
        if execution.get("retrieval_status") not in RETRIEVAL_STATUSES:
            add("$.execution.retrieval_status", f"must be one of {sorted(RETRIEVAL_STATUSES)}")
        # 未知的历史派发/重试次数允许省略；提供时必须非负，不能用 0 冒充。
        if "retry_count" in execution:
            retries = execution["retry_count"]
            if not isinstance(retries, int) or isinstance(retries, bool) or retries < 0:
                add("$.execution.retry_count", "must be a non-negative integer when provided")

    sources = data.get("sources")
    source_ids: set[str] = set()
    if isinstance(sources, list):
        for index, source in enumerate(sources):
            path = f"$.sources[{index}]"
            if not isinstance(source, dict):
                add(path, "source must be an object")
                continue
            source_id = _source_id(source)
            if source_id is None:
                add(path, "source requires a non-empty source_id/id")
            elif source_id in source_ids:
                add(f"{path}.source_id", f"duplicate source ID: {source_id}")
            else:
                source_ids.add(source_id)

    claims = data.get("claims")
    unverified = data.get("unverified_items")
    unverified_text = json.dumps(unverified, ensure_ascii=False) if isinstance(unverified, list) else ""
    if isinstance(claims, list):
        for index, claim in enumerate(claims):
            path = f"$.claims[{index}]"
            if not isinstance(claim, dict):
                add(path, "claim must be an object")
                continue
            claim_id = claim.get("claim_id", claim.get("id", ""))
            refs = _claim_refs(claim)
            for ref in refs:
                if ref not in source_ids:
                    add(f"{path}.source_ids", f"reference does not resolve: {ref}")
            if not refs:
                status = str(claim.get("verification_status", ""))
                if status != "unverified" and str(claim_id) not in unverified_text:
                    add(path, "claim without sources needs verification_status='unverified' or an unverified_items entry")

    risks = data.get("risks")
    if isinstance(risks, list):
        for index, risk in enumerate(risks):
            if not isinstance(risk, dict):
                add(f"$.risks[{index}]", "risk must be an object")
                continue
            level = risk.get("level", risk.get("severity"))
            if level is not None and level not in RISK_LEVELS:
                add(f"$.risks[{index}].level", f"must be one of {sorted(RISK_LEVELS)}")
            if level and not (risk.get("reason") or risk.get("severity_reason")):
                add(f"$.risks[{index}].reason", "graded risk requires a reason")
            if level and level != "待核实" and not (risk.get("source_refs") or risk.get("evidence_refs")):
                add(f"$.risks[{index}].source_refs", "graded risk requires evidence references; use 待核实 if evidence is insufficient")

    stage_payload = data.get("stage_payload")
    if stage_payload is not None and not isinstance(stage_payload, dict):
        add("$.stage_payload", "value must be an object when present")
    return errors


def _self_test() -> int:
    base: dict[str, Any] = {
        "schema_version": "1.0",
        "handoff_id": "H-TEST",
        "task_id": "T-TEST",
        "from_agent": "corporate-counsel",
        "to_agent": "diligence-lead",
        "status": "completed",
        "task_goal": "test",
        "workflow": "single_member",
        "stage": "P1",
        "dataroom_snapshot": {
            "version": "V-TEST",
            "cutoff": "2026-11-30",
            "root": "tests/fixtures/aurora-software",
            "indexed_files": 12,
            "reviewed_files": 1,
        },
        **{key: [] for key in REQUIRED_ARRAYS},
        "execution": {"member_status": "completed", "retrieval_status": "not_attempted", "retry_count": 0},
    }
    assert validate_handoff(base) == []
    broken = json.loads(json.dumps(base))
    broken["team"] = "not-used"
    broken["from_agent"] = "unknown"
    broken["sources"] = [{"source_id": "S1"}]
    broken["claims"] = [{"claim_id": "C1", "text": "unsupported", "source_ids": ["S2"]}]
    broken["risks"] = [{"level": "高", "description": "no evidence"}]
    errors = validate_handoff(broken)
    paths = {item["path"] for item in errors}
    assert "$.from_agent" in paths
    assert "$.claims[0].source_ids" in paths
    assert "$.risks[0].reason" in paths
    assert any("source_refs" in path for path in paths)
    print("handoff validator self-test passed")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("handoff", nargs="?", type=Path)
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return _self_test()
    if args.handoff is None:
        parser.error("handoff path is required unless --self-test is used")
    try:
        data = load_document(args.handoff)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"cannot read handoff: {exc}", file=sys.stderr)
        return 2
    errors = validate_handoff(data)
    if args.as_json:
        print(json.dumps({"valid": not errors, "errors": errors}, ensure_ascii=False, indent=2))
    elif errors:
        for error in errors:
            print(f"{error['path']}: {error['message']}", file=sys.stderr)
        print(f"handoff invalid: {len(errors)} error(s)", file=sys.stderr)
    else:
        print("handoff valid: required fields, agents, execution, source refs and risk reasons OK")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
