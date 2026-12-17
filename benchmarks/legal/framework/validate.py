#!/usr/bin/env python3
"""Validate legal benchmark records, provenance, hashes and oracle isolation."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any

from .schema import (
    CATEGORIES,
    DATA_ROOT,
    INDEX_PATH,
    MANIFEST_PATH,
    ORACLE_KEYS,
    ORACLE_PATH,
    PACKAGES,
    PUBLIC_CANDIDATES_PATH,
    PUBLIC_REFERENCES_PATH,
    STATUSES,
    SYNTHETIC_PATH,
    SYNTHETIC_V2_PATH,
    digest,
    read_json,
    read_jsonl,
)
from .task23 import V1_SHA256, sha256_file, validate_set as validate_task23_v2


def _safe_file(rel: str) -> Path | None:
    path = PurePosixPath(rel)
    if not rel or path.is_absolute() or ".." in path.parts:
        return None
    root = DATA_ROOT.parent
    resolved = (root / path).resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError:
        return None
    return resolved if resolved.is_file() else None


def _contains_oracle_key(value: Any, path: str = "") -> list[str]:
    hits: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            if key in ORACLE_KEYS:
                hits.append(child_path)
            hits.extend(_contains_oracle_key(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            hits.extend(_contains_oracle_key(child, f"{path}[{index}]"))
    return hits


def validate() -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    if not INDEX_PATH.exists():
        return {"ok": False, "errors": ["index missing; run build first"], "warnings": [], "summary": {}}
    rows = read_jsonl(INDEX_PATH)
    ids = [row.get("case_id") for row in rows]
    if any(not isinstance(x, str) or not x for x in ids):
        errors.append("missing case_id")
    if len(ids) != len(set(ids)):
        errors.append("duplicate case_id")

    oracle_doc = read_json(ORACLE_PATH) if ORACLE_PATH.exists() else {}
    synthetic_oracles = oracle_doc.get("records", {})
    public_references = read_json(PUBLIC_REFERENCES_PATH) if PUBLIC_REFERENCES_PATH.exists() else {}
    public_candidates = read_json(PUBLIC_CANDIDATES_PATH).get("candidates", [])
    public_by_external = {c["external_id"]: c for c in public_candidates}

    matrix: Counter[tuple[str, str]] = Counter()
    suites: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    modalities: Counter[str] = Counter()
    priority = 0

    for index, row in enumerate(rows):
        where = row.get("case_id") or f"rows[{index}]"
        if row.get("schema_version") != "legal-case-v1":
            errors.append(f"{where}: invalid schema_version")
        if row.get("status") not in STATUSES:
            errors.append(f"{where}: invalid status")
        if row.get("split") not in {"development", "candidate", "held_out"}:
            errors.append(f"{where}: invalid split")
        if not isinstance(row.get("visible_input"), dict) or not row["visible_input"]:
            errors.append(f"{where}: empty visible_input")
        leaks = _contains_oracle_key(row.get("visible_input"))
        if leaks:
            errors.append(f"{where}: oracle fields in visible_input: {leaks}")
        if row.get("content_sha256"):
            body = {k: v for k, v in row.items() if k != "content_sha256"}
            if digest(body) != row["content_sha256"]:
                errors.append(f"{where}: content_sha256 mismatch")
        else:
            errors.append(f"{where}: missing content_sha256")

        source = row.get("source") or {}
        source_file = source.get("source_file")
        if source_file and not _safe_file(source_file):
            errors.append(f"{where}: missing/unsafe source_file {source_file}")
        for package in row.get("candidate_packages") or []:
            if package not in PACKAGES:
                errors.append(f"{where}: unknown candidate package {package}")
        if row.get("package") is not None and row["package"] not in PACKAGES:
            errors.append(f"{where}: unknown package")

        oracle_ref = row.get("oracle_ref") or {}
        oracle_path = oracle_ref.get("path")
        if not oracle_path or not _safe_file(oracle_path):
            errors.append(f"{where}: missing/unsafe oracle path {oracle_path}")
        if row["suite_id"] == "task23-synthetic-v1":
            package, category = row.get("package"), row.get("category")
            if package not in PACKAGES or category not in CATEGORIES:
                errors.append(f"{where}: invalid package/category")
            else:
                matrix[(package, category)] += 1
            oracle = synthetic_oracles.get(row["case_id"])
            if not oracle:
                errors.append(f"{where}: missing synthetic oracle")
            elif digest({k: v for k, v in oracle.items() if k != "record_id"}) != oracle_ref.get("sha256"):
                errors.append(f"{where}: synthetic oracle digest mismatch")
            if row.get("status") != "executable":
                errors.append(f"{where}: Task23 row must be executable")
        elif row["suite_id"].startswith("public-"):
            external_id = source.get("external_id")
            candidate = public_by_external.get(external_id)
            reference = public_references.get(external_id)
            if not candidate:
                errors.append(f"{where}: missing public candidate {external_id}")
            if not reference:
                errors.append(f"{where}: missing public reference {external_id}")
            else:
                body = {k: v for k, v in reference.items() if k != "confidentiality"}
                if digest(body) != oracle_ref.get("sha256"):
                    errors.append(f"{where}: public oracle digest mismatch")
            if row["status"] == "executable":
                errors.append(f"{where}: unreviewed public candidate cannot be executable")
            if row["execution"].get("task23_priority"):
                priority += 1

        suites[row["suite_id"]] += 1
        statuses[row["status"]] += 1
        modalities[row.get("modality", "unknown")] += 1
        if (row.get("review") or {}).get("legal_review_status") != "lawyer_verified":
            warnings.append(f"{where}: legal rubric not lawyer-verified")

    expected_synthetic = len(PACKAGES) * len(CATEGORIES)
    if len(rows) != expected_synthetic + len(public_candidates):
        errors.append(f"case count {len(rows)} != {expected_synthetic} + {len(public_candidates)}")
    if len(public_candidates) != len(public_references):
        errors.append("public candidate/reference count mismatch")
    for package in PACKAGES:
        for category in CATEGORIES:
            if matrix[(package, category)] != 1:
                errors.append(f"{package}/{category}: expected 1, got {matrix[(package, category)]}")

    # Task 1 freeze and current v2 contract.  The normalized v1 index remains
    # historical derived data; current run/score loading is handled by task23.
    if not SYNTHETIC_PATH.is_file():
        errors.append("frozen task23-v1.json missing")
    elif sha256_file(SYNTHETIC_PATH) != V1_SHA256:
        errors.append(
            f"task23-v1.json SHA256 changed: expected {V1_SHA256}, "
            f"got {sha256_file(SYNTHETIC_PATH)}"
        )
    if not SYNTHETIC_V2_PATH.is_file():
        errors.append("task23-v2.json missing")
    else:
        v2_report = validate_task23_v2(read_json(SYNTHETIC_V2_PATH))
        errors.extend(f"v2: {error}" for error in v2_report["errors"])

    # Verify the frozen original and every file declared by the source manifest.
    if read_json(SYNTHETIC_PATH).get("cases"):
        original = read_json(SYNTHETIC_PATH)["cases"]
        original_ids = {f"synthetic:task23-v1:{c['id']}" for c in original}
        indexed_ids = {r["case_id"] for r in rows if r["suite_id"] == "task23-synthetic-v1"}
        if original_ids != indexed_ids:
            errors.append("synthetic index IDs differ from frozen Task23 JSON")
    source_manifest_path = DATA_ROOT / "public" / "candidates" / "source-manifest.json"
    if source_manifest_path.exists():
        source_manifest = read_json(source_manifest_path)
        for source_name, source in source_manifest.get("sources", {}).items():
            if not source.get("data_license"):
                errors.append(f"{source_name}: missing data license")
            for rel, expected_hash in source.get("files", {}).items():
                path = DATA_ROOT / "public" / "raw" / source_name / rel
                if not path.is_file():
                    errors.append(f"{source_name}: missing raw file {rel}")
                elif digest(path.read_bytes()) != expected_hash:
                    errors.append(f"{source_name}: raw file hash mismatch {rel}")
    else:
        errors.append("public source manifest missing")

    if MANIFEST_PATH.exists():
        manifest = read_json(MANIFEST_PATH)
        for rel, expected_hash in manifest.get("files", {}).items():
            path = DATA_ROOT.parent / rel
            if not path.is_file():
                errors.append(f"manifest file missing: {rel}")
            elif digest(path.read_bytes()) != expected_hash:
                errors.append(f"manifest file hash mismatch: {rel}")
    else:
        warnings.append("dataset manifest missing; run build")

    summary = {
        "total": len(rows),
        "by_suite": dict(sorted(suites.items())),
        "by_status": dict(sorted(statuses.items())),
        "by_modality": dict(sorted(modalities.items())),
        "synthetic_packages": len({r["package"] for r in rows if r["suite_id"] == "task23-synthetic-v1"}),
        "synthetic_categories": {c: sum(r.get("category") == c for r in rows) for c in CATEGORIES},
        "public_priority": priority,
        "warnings": len(warnings),
    }
    return {"ok": not errors, "errors": errors, "warnings": warnings[:30], "summary": summary}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quiet", action="store_true", help="only print errors and summary")
    args = parser.parse_args()
    report = validate()
    if args.quiet:
        report.pop("warnings", None)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
