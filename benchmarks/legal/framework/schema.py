"""Shared constants and digest helpers for legal benchmark packages."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

LEGAL_ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = LEGAL_ROOT / "data"
SYNTHETIC_PATH = DATA_ROOT / "synthetic" / "task23-v1.json"
SYNTHETIC_V2_PATH = DATA_ROOT / "synthetic" / "task23-v2.json"
PUBLIC_CANDIDATES_PATH = DATA_ROOT / "public" / "candidates" / "candidates.json"
PUBLIC_REFERENCES_PATH = DATA_ROOT / "public" / "candidates" / "references.json"
INDEX_PATH = DATA_ROOT / "normalized" / "cases.jsonl"
ORACLE_PATH = DATA_ROOT / "normalized" / "oracles" / "task23-v1.json"
MANIFEST_PATH = LEGAL_ROOT / "manifests" / "dataset-manifest.json"

# 与后端专家分类词表中的医学类保持一致； benchmark 只构造当前法律包矩阵。
_MEDICAL_CATEGORY_IDS = frozenset(
    {
        "clinical",
        "wellness",
        "research",
        "med-compliance",
        "med-contracts",
        "med-language",
        "medical-informatics",
        "medical-quality",
    }
)


def _discover_packages() -> tuple[str, ...]:
    """从磁盘专家 manifest 动态发现当前法律包清单。"""
    experts_root = Path(__file__).resolve().parents[3] / "backend" / ".prismclaw" / "experts"
    law: list[str] = []
    for manifest_path in sorted(experts_root.glob("*/.plugin/plugin.json")):
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        if data.get("categoryId") not in _MEDICAL_CATEGORY_IDS:
            law.append(manifest_path.parent.parent.name)
    return tuple(sorted(law))

PACKAGES = _discover_packages()
CATEGORIES = ("normal", "insufficient", "boundary", "fabrication", "high_risk")
STATUSES = ("executable", "candidate", "unmapped", "disabled")

# Fields that must never be copied into a model-visible input record.
ORACLE_KEYS = frozenset({
    "answer", "answers", "gold", "golden", "expected_points", "forbidden",
    "rubric", "rubrics", "evaluation_hints", "evaluation_prompt",
    "expected_inquiries", "memo_expectations", "court_record", "facts",
    "key", "key_middle", "reference_answer",
})


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    if isinstance(value, (bytes, bytearray)):
        return hashlib.sha256(value).hexdigest()
    if isinstance(value, str):
        value = value.encode("utf-8")
        return hashlib.sha256(value).hexdigest()
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(canonical_json(row) + "\n" for row in rows), encoding="utf-8")
