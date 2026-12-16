from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]  # 无官方 stub

_SCHEMA_RELATIVE_PATH = Path("references") / "handoff-schema.json"
_MAX_ERRORS = 8


@lru_cache(maxsize=64)
def _load_validator(root_text: str, mtime_ns: int) -> Draft202012Validator:
    del mtime_ns  # cache key: schema changes restart the runtime in production
    root = Path(root_text)
    schema_path = (root / _SCHEMA_RELATIVE_PATH).resolve()
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _schema_path(expert_root: Path | None) -> Path | None:
    if expert_root is None:
        return None
    root = expert_root.resolve()
    path = (root / _SCHEMA_RELATIVE_PATH).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return None
    return path if path.is_file() else None


def validate_handoff_object(
    handoff: dict[str, Any] | None,
    *,
    expert_root: Path | None,
    schema_relative_path: str = "references/handoff-schema.json",
) -> dict[str, Any]:
    """Validate a team handoff with its declarative package JSON Schema.

    This intentionally does not execute package Python. ``invalid`` describes
    the handoff only; it does not rewrite the member's execution outcome.
    """
    path = _schema_path(expert_root)
    if path is None:
        return {"status": "not_configured", "errors": [], "schema": None}
    if handoff is None:
        return {
            "status": "not_provided",
            "errors": [],
            "schema": schema_relative_path,
        }

    try:
        stat = path.stat()
        validator = _load_validator(str(path.parent.parent), stat.st_mtime_ns)
        errors = sorted(
            validator.iter_errors(handoff),
            key=lambda error: (list(error.absolute_path), error.message),
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return {
            "status": "error",
            "errors": [{"path": "$schema", "message": str(exc)[:300]}],
            "schema": schema_relative_path,
        }

    if not errors:
        return {"status": "valid", "errors": [], "schema": schema_relative_path}

    rendered_errors: list[dict[str, str]] = []
    for error in errors[:_MAX_ERRORS]:
        base = "$." + ".".join(str(part) for part in error.absolute_path)
        # 不能复用 path：本函数开头它已经是 schema 文件的 Path。
        error_path = base
        if error.validator == "required":
            match = re.search(r"'([^']+)' is a required property", error.message)
            if match:
                error_path = f"{base.rstrip('.')}.{match.group(1)}"
        rendered_errors.append({"path": error_path, "message": error.message[:500]})

    return {
        "status": "invalid",
        "errors": rendered_errors,
        "error_count": len(errors),
        "schema": schema_relative_path,
    }
