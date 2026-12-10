"""Shared helpers for the consultation package's offline checks."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
HANDOFF_FIELDS = (
    "schema_version",
    "status",
    "agent_name",
    "task_goal",
    "workflow",
    "stage",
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
TEXT_FIELDS = {
    "schema_version",
    "status",
    "agent_name",
    "task_goal",
    "workflow",
    "stage",
}
ARRAY_FIELDS = tuple(field for field in HANDOFF_FIELDS if field not in TEXT_FIELDS)
YAML_BLOCK_RE = re.compile(r"```ya?ml\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)


def load_yaml_or_handoff(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError:
        matches = YAML_BLOCK_RE.findall(text)
        if len(matches) != 1:
            raise ValueError(
                "input is neither valid YAML nor a document containing exactly one YAML block"
            ) from None
        return yaml.safe_load(matches[0])


def load_manifest(root: Path = PACKAGE_ROOT) -> dict[str, Any]:
    raw = json.loads((root / ".plugin" / "plugin.json").read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("manifest must be a JSON object")
    return raw


def emit(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    errors = payload.get("errors", [])
    warnings = payload.get("warnings", [])
    print(f"{payload.get('ok', not errors)}: {len(errors)} error(s), {len(warnings)} warning(s)")
    for item in errors:
        print(f"ERROR {item}")
    for item in warnings:
        print(f"WARN  {item}")
