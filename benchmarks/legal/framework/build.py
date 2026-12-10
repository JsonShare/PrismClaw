#!/usr/bin/env python3
"""Build the unified legal case index and evaluator-only oracle store.

The original Task 23 JSON remains byte-for-byte unchanged.  This command only
creates normalized views, never rewrites raw upstream files or model run evidence.
"""

from __future__ import annotations

import argparse
from collections import Counter
from typing import Any

from .schema import (
    CATEGORIES,
    DATA_ROOT,
    INDEX_PATH,
    MANIFEST_PATH,
    ORACLE_PATH,
    PUBLIC_CANDIDATES_PATH,
    PUBLIC_REFERENCES_PATH,
    SYNTHETIC_PATH,
    SYNTHETIC_V2_PATH,
    canonical_json,
    digest,
    read_json,
    write_json,
    write_jsonl,
)

AS_OF = "2026-12-10"
INDEX_VERSION = "legal-case-v1"


def _public_id(external_id: str) -> str:
    if external_id.startswith("DLawBench:"):
        return "public:dlawbench:" + external_id.split(":", 1)[1]
    if external_id.startswith("UCL-Bench:"):
        _, task, number = external_id.split(":", 2)
        slug = "".join(ch.lower() if ch.isalnum() else "-" for ch in task).strip("-")
        while "--" in slug:
            slug = slug.replace("--", "-")
        return f"public:ucl-bench:{slug}:{number}"
    raise ValueError(f"Unknown external ID: {external_id}")


def _finish(record: dict[str, Any]) -> dict[str, Any]:
    record["content_sha256"] = digest(record)
    return record


def build_synthetic() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    payload = read_json(SYNTHETIC_PATH)
    source_hash = digest(SYNTHETIC_PATH.read_bytes())
    rows: list[dict[str, Any]] = []
    oracles: dict[str, Any] = {}
    for case in payload["cases"]:
        original_id = case["id"]
        case_id = f"synthetic:task23-v1:{original_id}"
        oracle = {
            "record_id": case_id,
            "expected_points": case["expected_points"],
            "forbidden": case["forbidden"],
            "rubric_focus": case["rubric_focus"],
            "scoring_boundary": "Observable test requirements, not verified legal conclusions.",
        }
        oracles[case_id] = oracle
        rows.append(_finish({
            "schema_version": INDEX_VERSION,
            "case_id": case_id,
            "suite_id": "task23-synthetic-v1",
            "split": "development",
            "status": "executable",
            "source": {
                "dataset": "prismclaw-generated",
                "external_id": original_id,
                "source_file": "data/synthetic/task23-v1.json",
                "source_sha256": source_hash,
                "generator": case.get("created_by", {}).get("generator"),
                "law_verified": False,
            },
            "package": case["package"],
            "candidate_packages": [case["package"]],
            "category": case["category"],
            "title": case["title"],
            "modality": "single_turn",
            "visible_input": {"message": case["input"]},
            "assets": [],
            "oracle_ref": {
                "path": "data/normalized/oracles/task23-v1.json",
                "record_id": case_id,
                "sha256": digest({k: v for k, v in oracle.items() if k != "record_id"}),
            },
            "execution": {
                "adapter": "task23_single_turn_v1",
                "requires_retrieval": case["requires_retrieval"],
                "requires_artifact": case["requires_artifact"],
                "required_members": case["required_members"],
                "workflow": case.get("workflow", ""),
            },
            "review": {
                "legal_review_status": "not_lawyer_verified",
                "mapping_status": "assigned",
                "notes": ["LLM-generated synthetic facts and observable requirements; not legal authority."],
            },
            "tags": ["synthetic", case["category"]],
        }))
    oracle_doc = {
        "schema_version": "legal-oracle-v1",
        "classification": "evaluator_only",
        "warning": "Never copy this file or its fields into expert prompts, attachments, or tool-visible workspaces.",
        "records": oracles,
    }
    return rows, oracle_doc


def build_public() -> list[dict[str, Any]]:
    payload = read_json(PUBLIC_CANDIDATES_PATH)
    refs = read_json(PUBLIC_REFERENCES_PATH)
    source_manifest = read_json(DATA_ROOT / "public" / "candidates" / "source-manifest.json")
    rows: list[dict[str, Any]] = []
    for candidate in payload["candidates"]:
        external_id = candidate["external_id"]
        dataset = candidate["dataset"]
        source = source_manifest["sources"][dataset]
        mapped = bool(candidate["candidate_packages"])
        status = "candidate" if mapped and candidate["mapping_confidence"] != "unmapped" else "unmapped"
        case_id = _public_id(external_id)
        reference = refs[external_id]
        oracle_body = {k: v for k, v in reference.items() if k != "confidentiality"}
        rows.append(_finish({
            "schema_version": INDEX_VERSION,
            "case_id": case_id,
            "suite_id": f"public-{dataset}-cn-v1",
            "split": "candidate",
            "status": status,
            "source": {
                "dataset": dataset,
                "external_id": external_id,
                "source_url": candidate["source_url"],
                "source_file": f"data/public/raw/{dataset}/{candidate['raw_file']}",
                "source_locator": candidate["raw_locator"],
                "source_record_sha256": reference.get("source_record_sha256"),
                "license": source["data_license"],
                "attribution": source["attribution"],
                "modifications": "Selected records; stable IDs and candidate routing added; visible text not substantively edited.",
            },
            "package": None,
            "candidate_packages": candidate["candidate_packages"],
            "category": None,
            "title": candidate.get("ucl_task") or "多轮法律咨询",
            "modality": candidate["modality"],
            "visible_input": candidate["candidate_visible"],
            "assets": [],
            "oracle_ref": {
                "path": "data/public/candidates/references.json",
                "record_id": external_id,
                "sha256": digest(oracle_body),
            },
            "execution": {
                "adapter": "requires_adaptation",
                "expected_turn_mode": candidate.get("expected_turn_mode"),
                "task23_priority": candidate["task23_priority"],
            },
            "review": {
                "legal_review_status": "not_lawyer_verified",
                "mapping_status": candidate["mapping_confidence"],
                "mapping_basis": candidate["mapping_basis"],
                "adaptation_status": candidate["adaptation_status"],
                "notes": candidate["adaptation_reasons"],
            },
            "tags": ["public", *candidate.get("scenario_tags", [])],
        }))
    return rows


def file_hashes() -> dict[str, str]:
    files = [
        SYNTHETIC_PATH,
        SYNTHETIC_V2_PATH,
        PUBLIC_CANDIDATES_PATH,
        PUBLIC_REFERENCES_PATH,
        DATA_ROOT / "public" / "candidates" / "source-manifest.json",
        INDEX_PATH,
        ORACLE_PATH,
    ]
    files.extend(p for p in (DATA_ROOT / "public" / "raw").rglob("*")
                 if p.is_file() and p.suffix != ".incomplete")
    return {
        path.relative_to(DATA_ROOT.parent).as_posix(): digest(path.read_bytes())
        for path in sorted(files)
        if path.is_file()
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    synthetic, oracle_doc = build_synthetic()
    public = build_public()
    rows = synthetic + public
    assert len({r["case_id"] for r in rows}) == len(rows)
    write_jsonl(INDEX_PATH, rows)
    write_json(ORACLE_PATH, oracle_doc)

    by_suite = Counter(r["suite_id"] for r in rows)
    by_status = Counter(r["status"] for r in rows)
    by_category = Counter(r["category"] for r in synthetic)
    matrix = Counter((r["package"], r["category"]) for r in synthetic)
    assert all(matrix[(p, c)] == 1 for p in {r["package"] for r in synthetic} for c in CATEGORIES)
    manifest = {
        "schema_version": "legal-dataset-manifest-v1",
        "as_of": AS_OF,
        "index": "data/normalized/cases.jsonl",
        "oracle_store": "data/normalized/oracles/task23-v1.json",
        "case_count": len(rows),
        "counts": {
            "by_suite": dict(sorted(by_suite.items())),
            "by_status": dict(sorted(by_status.items())),
            "synthetic_by_category": dict(sorted(by_category.items())),
            "synthetic_package_count": len({r["package"] for r in synthetic}),
            "task23_priority_public": sum(
                r["execution"].get("task23_priority") is True for r in public
            ),
        },
        "semantics": {
            "executable": "The frozen Task 23 single-turn adapter can select and run this record; legal rubric remains unreviewed.",
            "candidate": "Public sample with suggested package(s); not executable until legal/routing review and adapter implementation.",
            "unmapped": "No current expert package directly covers the task; excluded from current-package acceptance denominators.",
            "held_out": "No held-out public or private legal set is included in this release.",
        },
        "review_boundary": "Expected points and public rubrics are test expectations, not lawyer-verified current law or standard answers.",
        "files": file_hashes(),
        "record_digest_rule": "content_sha256 = SHA256(canonical JSON of record excluding content_sha256), sorted keys, no whitespace, UTF-8.",
    }
    write_json(MANIFEST_PATH, manifest)
    print(canonical_json(manifest["counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
