#!/usr/bin/env python3
"""Validate required handoff fields and local source-ID references.

This is a structural checker. It does not verify facts, source authenticity,
legal validity, or that an agent actually ran.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from _common import ARRAY_FIELDS, TEXT_FIELDS, emit, load_yaml_or_handoff


def validate_handoff(data: Any, *, stage: str | None = None) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["handoff root must be a mapping/object"]

    for field in TEXT_FIELDS:
        if field not in data:
            errors.append(f"missing required field: {field}")
    for field in TEXT_FIELDS:
        if field in data and not isinstance(data[field], str):
            errors.append(f"{field}: expected string")
    for field in ARRAY_FIELDS:
        if field in data and not isinstance(data[field], list):
            errors.append(f"{field}: expected array/list")
    if data.get("schema_version") not in (None, "1.0", 1):
        errors.append("schema_version: expected '1.0'")
    if stage and data.get("stage") != stage:
        errors.append(f"stage: expected {stage!r}, got {data.get('stage')!r}")

    sources = data.get("sources") if isinstance(data.get("sources"), list) else []
    source_ids: set[str] = set()
    for index, source in enumerate(sources):
        if isinstance(source, str):
            continue
        if not isinstance(source, dict):
            errors.append(f"sources[{index}]: expected object or string")
            continue
        source_id = source.get("id")
        if not source_id:
            errors.append(f"sources[{index}]: missing id")
            continue
        if source_id in source_ids:
            errors.append(f"sources[{index}]: duplicate id {source_id!r}")
        source_ids.add(str(source_id))

    claims = data.get("claims") if isinstance(data.get("claims"), list) else []
    for index, claim in enumerate(claims):
        if not isinstance(claim, dict):
            continue
        claim_id = claim.get("id", f"claims[{index}]")
        refs = claim.get("source_ids", [])
        if not isinstance(refs, list):
            errors.append(f"{claim_id}: source_ids must be a list")
            continue
        if not refs and claim.get("verification") == "verified_original":
            errors.append(f"{claim_id}: verified_original claim requires at least one source_id")
        for ref in refs:
            if not isinstance(ref, str):
                errors.append(f"{claim_id}: non-string source reference {ref!r}")
            elif ":" not in ref and ref not in source_ids:
                errors.append(f"{claim_id}: unknown source_id {ref!r}")
        if claim.get("verification") == "verified_original":
            if any(
                isinstance(ref, str) and ":" not in ref and ref in source_ids
                and next(
                    (
                        source.get("text_scope")
                        for source in sources
                        if isinstance(source, dict) and source.get("id") == ref
                    ),
                    None,
                ) in {"snippet", "snippet_only", "search_snippet"}
                for ref in refs
            ):
                errors.append(f"{claim_id}: verified_original claim cannot rely on a snippet-only source")
            if not claim.get("pinpoint"):
                errors.append(f"{claim_id}: verified_original claim requires pinpoint")

    assumptions = data.get("assumptions") if isinstance(data.get("assumptions"), list) else []
    confirmed_ids: set[str] = set()
    for fact in data.get("confirmed_facts") or []:
        if isinstance(fact, dict) and fact.get("id"):
            confirmed_ids.add(str(fact["id"]))
    for index, assumption in enumerate(assumptions):
        if not isinstance(assumption, dict):
            continue
        assumption_id = assumption.get("id")
        if assumption_id and str(assumption_id) in confirmed_ids:
            errors.append(f"assumptions[{index}]: {assumption_id!r} also appears as confirmed fact")
        if assumption.get("mutually_exclusive") and not assumption.get("branch_id"):
            errors.append(f"assumptions[{index}]: mutually exclusive branch requires branch_id")

    risks = data.get("risks") if isinstance(data.get("risks"), list) else []
    for index, risk in enumerate(risks):
        if isinstance(risk, dict):
            if not risk.get("level") or not risk.get("description"):
                errors.append(f"risks[{index}]: level and description are required")
            if risk.get("level") and not risk.get("reason"):
                errors.append(f"risks[{index}]: reason is required")

    review = data.get("review_result")
    if review == "changes_required":
        blocking = data.get("blocking_issues")
        if not isinstance(blocking, list) or not blocking:
            errors.append("changes_required: blocking_issues must be a non-empty list")
        else:
            required = {"location", "problem", "return_to", "required_fix"}
            for index, issue in enumerate(blocking):
                if not isinstance(issue, dict):
                    errors.append(f"blocking_issues[{index}]: expected object")
                    continue
                missing = sorted(required - issue.keys())
                if missing:
                    errors.append(f"blocking_issues[{index}]: missing {', '.join(missing)}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--stage")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    try:
        data = load_yaml_or_handoff(args.path)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        payload = {"ok": False, "errors": [f"cannot load handoff: {exc}"], "warnings": []}
        emit(payload, as_json=args.as_json)
        return 2
    errors = validate_handoff(data, stage=args.stage)
    payload = {
        "ok": not errors,
        "path": str(args.path),
        "errors": errors,
        "warnings": ["structural validation only; facts, sources and legal conclusions remain unverified"],
    }
    emit(payload, as_json=args.as_json)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
