from __future__ import annotations

import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from prismclaw.infra.workspace_paths import session_dir_in

_NON_FILE_PREFIXES = (
    "request:",
    "task:",
    "run:",
    "agent:",
    "ag:",
    "ar:",
    "pt:",
    "http://",
    "https://",
    "mcp:",
)


def apply_runtime_handoff_identity(
    handoff: dict[str, Any],
    *,
    agent_name: str,
    task_goal: str,
    task_id: str | None,
    parent_agent: str | None,
    outcome: str,
    authoritative_sender: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """Fill identity/execution facts proven by the runtime.

    Business status, workflow/stage, retrieval status and analytical content
    remain model-owned. Existing non-empty values are normally preserved.
    ``authoritative_sender`` is for the actual submit_handoff call: the child
    execution identity must correct model-guessed qualified agent names.
    """
    updated = dict(handoff)
    filled: list[str] = []

    def fill(key: str, value: object, *, authoritative: bool = False) -> None:
        if value in (None, ""):
            return
        previous = updated.get(key)
        if not authoritative and key in updated and previous not in (None, ""):
            return
        if previous == value:
            return
        updated[key] = value
        filled.append(key)

    # 错误协议版本不能静默改成 1.0；handoff_id 在真实提交时由运行时生成，
    # 旧文本聚合则保留已有非空 ID 用于追溯。
    fill("schema_version", "1.0")
    fill(
        "handoff_id",
        (
            f"H-SUBMIT-{uuid.uuid4().hex[:16]}"
            if authoritative_sender
            else f"H-RUNTIME-{uuid.uuid4().hex[:16]}"
        ),
        authoritative=authoritative_sender,
    )
    fill("task_id", task_id, authoritative=authoritative_sender)
    fill("agent_name", agent_name, authoritative=authoritative_sender)
    fill("agent_id", agent_name, authoritative=authoritative_sender)
    fill("from_agent", agent_name, authoritative=authoritative_sender)
    # to_agent 可能是成员建议的下一阶段接收方，不能无条件覆盖为 lead。
    fill("to_agent", parent_agent)
    fill(
        "task_goal",
        task_goal.strip()[:4000],
        authoritative=authoritative_sender,
    )

    raw_execution = updated.get("execution")
    execution = {} if not isinstance(raw_execution, dict) else dict(raw_execution)
    member_status = {
        "success": "completed",
        "timeout": "timeout",
        "aborted": "failed",
        "error": "failed",
        "budget_exhausted": "truncated",
    }.get(outcome)
    if member_status and execution.get("member_status") in (None, ""):
        execution["member_status"] = member_status
        filled.append("execution.member_status")
    # retry_count 可能包含主理人此前的派发重试，聚合器无法仅凭本次 result 证明，
    # 因此不默认填 0；由调用方或真实重试记录显式提供。
    if execution:
        updated["execution"] = execution

    return updated, filled


def validate_artifact_refs(
    refs: list[str],
    *,
    workspace_path: Path | None,
    child_session_id: str | None,
) -> dict[str, Any]:
    """Check declared local artifact refs without treating runtime IDs as files."""
    file_refs: list[str] = []
    skipped: list[str] = []
    for raw in refs:
        ref = str(raw or "").strip()
        if not ref:
            continue
        if ref.startswith(_NON_FILE_PREFIXES):
            skipped.append(ref)
            continue
        file_refs.append(ref)

    if not file_refs:
        return {
            "status": "no_file_refs",
            "checked": [],
            "missing": [],
            "skipped_runtime_refs": skipped,
        }
    if workspace_path is None or not child_session_id:
        return {
            "status": "unavailable",
            "checked": [],
            "missing": file_refs,
            "skipped_runtime_refs": skipped,
            "reason": "workspace or child session identity is unavailable",
        }

    workspace = Path(workspace_path).resolve()
    session_root = session_dir_in(workspace, child_session_id).resolve()
    checked: list[dict[str, Any]] = []
    missing: list[str] = []
    for ref in file_refs:
        candidates: list[Path] = []
        pure = PurePosixPath(ref.replace("\\", "/"))
        if ".." in pure.parts:
            candidates = []
        elif pure.is_absolute():
            candidates.append(Path(ref))
            if pure.parts[:2] == ("/", "workspace"):
                candidates.append(workspace / Path(*pure.parts[2:]))
        elif ref.startswith("project/"):
            candidates.append(workspace / ref.removeprefix("project/"))
        elif ref.startswith("outbox/"):
            candidates.append(session_root / "outbox" / ref.removeprefix("outbox/"))
        elif ref.startswith("sessions/"):
            candidates.append(workspace / ref)
        else:
            candidates.append(session_root / "outbox" / ref)

        existing: str | None = None
        for candidate in candidates:
            try:
                resolved = candidate.resolve()
                resolved.relative_to(workspace)
            except (OSError, ValueError):
                continue
            if resolved.is_file():
                existing = resolved.relative_to(workspace).as_posix()
                break
        checked.append({"ref": ref, "exists": existing is not None, "path": existing})
        if existing is None:
            missing.append(ref)

    return {
        "status": "valid" if not missing else "missing",
        "checked": checked,
        "missing": missing,
        "skipped_runtime_refs": skipped,
    }
