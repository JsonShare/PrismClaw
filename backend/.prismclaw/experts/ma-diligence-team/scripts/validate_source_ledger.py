#!/usr/bin/env python3
"""Validate a package-local legal source ledger's structure and references.

Usage:
    python scripts/validate_source_ledger.py ledger.json
    python scripts/validate_source_ledger.py ledger.yaml

This checker does not fetch sources or prove that an authority is genuine,
current, correctly quoted or applicable. It only catches missing identifiers,
locators, snippet/full-text inconsistencies and unresolved claim references.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def load(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    import yaml  # type: ignore

    return yaml.safe_load(text)


def validate_ledger(data: Any) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []

    def add(path: str, message: str) -> None:
        errors.append({"path": path, "message": message})

    if not isinstance(data, dict):
        return [{"path": "$", "message": "ledger must be an object"}]
    sources = data.get("sources")
    claims = data.get("claims")
    if not isinstance(sources, list):
        add("$.sources", "required array is missing")
        sources = []
    if claims is not None and not isinstance(claims, list):
        add("$.claims", "must be an array when present")
        claims = []

    source_ids: set[str] = set()
    for index, source in enumerate(sources):
        path = f"$.sources[{index}]"
        if not isinstance(source, dict):
            add(path, "source must be an object")
            continue
        source_id = source.get("source_id") or source.get("id")
        if not isinstance(source_id, str) or not source_id.strip():
            add(path, "non-empty source_id is required")
            continue
        if source_id in source_ids:
            add(path, f"duplicate source_id: {source_id}")
        source_ids.add(source_id)
        for key in ("title", "locator"):
            if not isinstance(source.get(key), str) or not source[key].strip():
                add(f"{path}.{key}", "non-empty string is required")
        scope = source.get("text_scope", "")
        verification = source.get("verification_status", source.get("validity", ""))
        if scope in {"snippet", "snippet_only", "abstract"} and verification in {
            "verified_original",
            "verified_full_text",
        }:
            add(path, "snippet/abstract source cannot be marked as verified full text")
        if source.get("url_or_path") and not isinstance(source["url_or_path"], str):
            add(f"{path}.url_or_path", "must be a string when present")

    for index, claim in enumerate(claims):
        path = f"$.claims[{index}]"
        if not isinstance(claim, dict):
            add(path, "claim must be an object")
            continue
        refs = claim.get("source_ids", [])
        if isinstance(refs, str):
            refs = [refs]
        if not isinstance(refs, list):
            add(f"{path}.source_ids", "must be an array or string")
            continue
        for ref in refs:
            if ref not in source_ids:
                add(f"{path}.source_ids", f"unresolved source reference: {ref}")
        if not refs and claim.get("verification_status") != "unverified":
            add(path, "claim without sources must be unverified")
        if refs and not (claim.get("pinpoint") or claim.get("locator")):
            add(path, "sourced legal claim needs pinpoint or locator")

    failed = data.get("failed_attempts", [])
    if not isinstance(failed, list):
        add("$.failed_attempts", "must be an array when present")
    else:
        for index, attempt in enumerate(failed):
            if not isinstance(attempt, dict):
                add(f"$.failed_attempts[{index}]", "must be an object")
                continue
            for key in ("source_or_tool", "query_or_question", "reason"):
                if not str(attempt.get(key, "")).strip():
                    add(f"$.failed_attempts[{index}].{key}", "must record the real attempt and failure reason")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()
    try:
        data = load(args.ledger)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"cannot read ledger: {exc}", file=sys.stderr)
        return 2
    errors = validate_ledger(data)
    if args.as_json:
        print(json.dumps({"valid": not errors, "errors": errors}, ensure_ascii=False, indent=2))
    elif errors:
        for error in errors:
            print(f"{error['path']}: {error['message']}", file=sys.stderr)
        print(f"source ledger invalid: {len(errors)} error(s)", file=sys.stderr)
    else:
        print("source ledger structure valid; authenticity and legal applicability remain unverified")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
