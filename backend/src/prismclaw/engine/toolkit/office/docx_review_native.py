"""DOCX native review artifact builder backed by the official docx-editor bridge.

This module intentionally keeps the integration surface narrow:

* `.docx` edits are suggestion-only; no direct-write compatibility path remains.
* Inputs must already use the official docx-editor paragraph handles (`paraId`)
  returned by `read_document`.
* The backend delegates tracked-change semantics to the published agent toolkit
  instead of re-implementing them locally.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from prismclaw.engine.toolkit.builtin.shared_tool_helpers import sha256hex
from prismclaw.schema.agent.review_errors import (
    DocxReviewEngineGapError,
    UnsupportedDocxChangeError,
)


@dataclass(frozen=True)
class SuggestedDocxChange:
    op: str
    ref: str
    search: str
    replace_with: str = ""
    insert_text: str = ""
    finding_id: str = ""


@dataclass(frozen=True)
class ReadDocxAgentTextResult:
    text: str


@dataclass(frozen=True)
class BuildDocxReviewArtifactResult:
    review_docx_bytes: bytes
    review_docx_sha: str
    pending_changes: int
    insertions: int
    deletions: int
    note: str
    operation_failures: tuple[dict[str, str], ...] = ()
    applied_finding_ids: tuple[str, ...] = ()


_SUPPORTED_DOCX_NATIVE_OPS = frozenset({"suggest_change", "insert_before"})


_BRIDGE_DIR = Path(__file__).resolve().parent / "docx_review_bridge"


def _bridge_path() -> Path:
    return _BRIDGE_DIR / "docx-review-bridge.mjs"


def _bridge_cwd() -> Path:
    return _BRIDGE_DIR


def _docx_para_ids(base_bytes: bytes) -> set[str]:
    snapshot_text = read_docx_agent_text(base_bytes).text
    return {para_id for para_id, _ in parse_read_document_lines(snapshot_text)}


# read_document 的行协议：每条记录一行 `[paraId] text`。段落文本自身的换行
# 会把一条记录折成多物理行，故解析必须把续行并回上一条，否则段落文本被
# 截断、后续 quote 会被误判 not_found。
_PARA_LINE_RE = re.compile(r"^\[([^\]]+)\]\s?(.*)$")


def parse_read_document_lines(text: str) -> list[tuple[str, str]]:
    """解析行协议为 (paraId, 段落文本) 列表；不带前缀的行并回上一条。"""
    entries: list[tuple[str, str]] = []
    for raw_line in text.split("\n"):
        match = _PARA_LINE_RE.match(raw_line)
        if match is None:
            if entries:
                para_id, para_text = entries[-1]
                entries[-1] = (para_id, f"{para_text}\n{raw_line}")
            continue
        entries.append((match.group(1).strip(), match.group(2)))
    return entries


def normalize_docx_suggested_changes(
    base_bytes: bytes,
    operations: list[dict[str, Any]],
) -> list[SuggestedDocxChange]:
    """Validate `.docx` suggest_change operations against current reviewer handles."""
    if not isinstance(operations, list) or not operations:
        raise UnsupportedDocxChangeError("operations must be a non-empty list")

    para_ids = _docx_para_ids(base_bytes)
    normalized: list[SuggestedDocxChange] = []

    for operation in operations:
        if not isinstance(operation, dict):
            raise UnsupportedDocxChangeError("every operation must be an object")

        op = str(operation.get("op") or "")
        ref = str(operation.get("ref") or "")
        if op not in _SUPPORTED_DOCX_NATIVE_OPS:
            raise UnsupportedDocxChangeError(
                f"docx native review does not support op '{op}'. "
                "Supported ops: suggest_change, insert_before."
            )
        if not ref:
            raise UnsupportedDocxChangeError("docx operation ref is required")
        if ref not in para_ids:
            raise UnsupportedDocxChangeError(f"docx paraId not found: {ref}")
        search = operation.get("search")
        if not isinstance(search, str) or not search:
            raise UnsupportedDocxChangeError(
                f"docx {op} requires non-empty string search for {ref}"
            )
        replace_with = operation.get("replaceWith", "")
        insert_text = operation.get("insertText", "")
        if op == "suggest_change" and not isinstance(replace_with, str):
            raise UnsupportedDocxChangeError(
                f"docx suggest_change requires string replaceWith for {ref}"
            )
        if op == "insert_before" and (not isinstance(insert_text, str) or not insert_text):
            raise UnsupportedDocxChangeError(
                f"docx insert_before requires non-empty string insertText for {ref}"
            )
        finding_id = str(operation.get("findingId") or "")
        normalized.append(
            SuggestedDocxChange(
                op=op,
                ref=ref,
                search=search,
                replace_with=replace_with,
                insert_text=insert_text,
                finding_id=finding_id,
            )
        )

    return normalized


def _parse_bridge_stdout(stdout: str, stderr: str) -> dict[str, Any]:
    raw = (stdout or "").strip()
    if not raw:
        raise DocxReviewEngineGapError(
            f"docx review bridge produced no stdout. stderr: {stderr.strip()}"
        )

    candidate = raw.splitlines()[-1]
    try:
        payload = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise DocxReviewEngineGapError(
            f"docx review bridge returned invalid JSON: {candidate}"
        ) from exc

    if not isinstance(payload, dict):
        raise DocxReviewEngineGapError("docx review bridge returned a non-object payload")
    return payload


def read_docx_agent_text(base_bytes: bytes) -> ReadDocxAgentTextResult:
    """Read a DOCX through the official reviewer bridge and return agent text."""
    node = shutil.which("node")
    if not node:
        raise DocxReviewEngineGapError("node executable not found")

    bridge_path = _bridge_path()
    bridge_cwd = _bridge_cwd()
    if not bridge_path.exists():
        raise DocxReviewEngineGapError(f"docx review bridge not found: {bridge_path}")

    with tempfile.TemporaryDirectory(prefix="prismclaw-docx-read-") as tmpdir:
        tmp_root = Path(tmpdir)
        input_path = tmp_root / "input.docx"
        input_path.write_bytes(base_bytes)

        proc = subprocess.run(
            [
                node,
                str(bridge_path),
                "read",
                "--input",
                str(input_path),
            ],
            cwd=str(bridge_cwd),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

        bridge_payload = _parse_bridge_stdout(proc.stdout, proc.stderr)
        if proc.returncode != 0 or not bridge_payload.get("ok"):
            error_text = str(
                bridge_payload.get("error") or proc.stderr.strip() or "unknown bridge error"
            )
            raise DocxReviewEngineGapError(error_text)

    return ReadDocxAgentTextResult(text=str(bridge_payload.get("text") or ""))


def build_docx_review_artifact(
    base_bytes: bytes,
    operations: list[dict[str, Any]],
    *,
    author: str = "PrismClaw Agent",
    collect_failures: bool = False,
) -> BuildDocxReviewArtifactResult:
    """Build tracked changes; by default any failed operation fails the batch."""
    normalized_changes = normalize_docx_suggested_changes(base_bytes, operations)

    node = shutil.which("node")
    if not node:
        raise DocxReviewEngineGapError("node executable not found")

    bridge_path = _bridge_path()
    bridge_cwd = _bridge_cwd()
    if not bridge_path.exists():
        raise DocxReviewEngineGapError(f"docx review bridge not found: {bridge_path}")

    payload = [
        {
            "op": change.op,
            "ref": change.ref,
            "search": change.search,
            "replaceWith": change.replace_with,
            "insertText": change.insert_text,
            "findingId": change.finding_id,
        }
        for change in normalized_changes
    ]

    with tempfile.TemporaryDirectory(prefix="prismclaw-docx-review-") as tmpdir:
        tmp_root = Path(tmpdir)
        input_path = tmp_root / "input.docx"
        operations_path = tmp_root / "operations.json"
        output_path = tmp_root / "review.docx"

        input_path.write_bytes(base_bytes)
        operations_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        proc = subprocess.run(
            [
                node,
                str(bridge_path),
                "build",
                "--input",
                str(input_path),
                "--operations",
                str(operations_path),
                "--output",
                str(output_path),
                "--author",
                author,
            ],
            cwd=str(bridge_cwd),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

        bridge_payload = _parse_bridge_stdout(proc.stdout, proc.stderr)
        if proc.returncode != 0 or not bridge_payload.get("ok"):
            error_text = str(
                bridge_payload.get("error") or proc.stderr.strip() or "unknown bridge error"
            )
            raise DocxReviewEngineGapError(error_text)
        if not output_path.exists():
            raise DocxReviewEngineGapError("docx review bridge did not produce an output file")

        review_docx_bytes = output_path.read_bytes()

    pending_changes = int(bridge_payload.get("pending_changes") or 0)
    operation_failures = tuple(
        failure
        for failure in bridge_payload.get("operation_failures", [])
        if isinstance(failure, dict)
    )
    applied_finding_ids = tuple(
        str(finding_id) for finding_id in bridge_payload.get("applied_finding_ids", [])
    )
    if operation_failures and not collect_failures:
        details = "; ".join(
            f"{failure.get('findingId') or failure.get('ref')}: {failure.get('error')}"
            for failure in operation_failures
        )
        raise DocxReviewEngineGapError(f"docx operation failed: {details}")
    if pending_changes <= 0 and not operation_failures:
        raise UnsupportedDocxChangeError("docx review artifact contains no pending tracked changes")

    return BuildDocxReviewArtifactResult(
        review_docx_bytes=review_docx_bytes,
        review_docx_sha=sha256hex(review_docx_bytes),
        pending_changes=pending_changes,
        insertions=int(bridge_payload.get("insertions") or 0),
        deletions=int(bridge_payload.get("deletions") or 0),
        note=str(bridge_payload.get("note") or ""),
        operation_failures=operation_failures,
        applied_finding_ids=applied_finding_ids,
    )
