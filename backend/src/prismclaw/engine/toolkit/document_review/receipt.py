"""文档审阅回执：绑定当前任务、物理报告、同 job apply report 与产物哈希。"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, TypeGuard, cast

from prismclaw.schema.agent.review_profile import RECEIPT_VERIFIER

if TYPE_CHECKING:
    from prismclaw.engine.execution.delivery.verifiers import ReceiptContext
    from prismclaw.schema.agent.task_types import DeliveryContract

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_COUNTS = ("total", "applied_inline", "applied_comment", "skipped")


def _sha(value: object) -> TypeGuard[str]:
    # 返回 True 即证明 value 是合法 SHA-256 字符串，TypeGuard 供调用方收窄
    return isinstance(value, str) and bool(_SHA256.fullmatch(value))


def _job_report_matches(report_path: Path, raw_report_path: object, job_id: str) -> bool:
    if not isinstance(raw_report_path, str) or "\\" in raw_report_path:
        return False
    relative_parts = raw_report_path.split("/")
    if (
        raw_report_path.startswith("/")
        or not relative_parts
        or any(part in {"", ".", ".."} for part in relative_parts)
    ):
        return False
    if len(relative_parts) < 3 or relative_parts[-3:-1] != ["outbox", job_id]:
        return False
    parts = report_path.parts
    return (
        len(parts) >= len(relative_parts)
        and parts[-len(relative_parts) :] == tuple(relative_parts)
        and report_path.name.endswith(".md")
        and report_path.is_file()
    )


def _valid_apply_report(
    report_path: Path,
    *,
    expected_sha256: str,
    report_sha256: str,
    source_sha256: str,
    contract: DeliveryContract,
) -> bool:
    job_dir = report_path.parent
    apply_path = job_dir.parent.parent / "tool_results" / job_dir.name / "apply_report.json"
    try:
        raw_apply_report = apply_path.read_bytes()
    except OSError:
        return False
    if hashlib.sha256(raw_apply_report).hexdigest() != expected_sha256:
        return False
    try:
        apply_report = json.loads(raw_apply_report.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    if not isinstance(apply_report, dict):
        return False
    engine = apply_report.get("engine")
    if not isinstance(engine, dict):
        return False
    profile = contract.profile
    if engine != {
        "name": contract.name,
        "profile_version": profile["version"],
        "profile_fingerprint": contract.profile_fingerprint,
    }:
        return False
    source = apply_report.get("source")
    if not isinstance(source, dict) or source.get("sha256") != source_sha256:
        return False
    if apply_report.get("report_sha256") != report_sha256:
        return False
    counts = {key: apply_report.get(key) for key in _COUNTS}
    if any(type(value) is not int or value < 0 for value in counts.values()):
        return False
    # 上面 type() 严格校验过：四个计数均为非负 int（bool 已被排除），仅在此收窄静态类型
    int_counts = cast(dict[str, int], counts)
    total = int_counts["total"]
    applied = int_counts["applied_inline"] + int_counts["applied_comment"]
    if total != applied + int_counts["skipped"]:
        return False
    items = apply_report.get("items")
    if not isinstance(items, list) or len(items) != total:
        return False
    if (
        sum(isinstance(item, dict) and item.get("delivery_status") == "applied" for item in items)
        != applied
    ):
        return False

    artifact_sha256 = apply_report.get("artifact_sha256")
    artifact_name = apply_report.get("artifact_name")
    if artifact_sha256 is None:
        return artifact_name is None and not any(
            path.is_file() and path.suffix.lower() in {".docx", ".pdf"}
            for path in job_dir.iterdir()
        )
    if (
        not isinstance(artifact_name, str)
        or artifact_name in {"", ".", ".."}
        or "/" in artifact_name
        or "\\" in artifact_name
        or Path(artifact_name).name != artifact_name
        or Path(artifact_name).suffix.lower() not in {".docx", ".pdf"}
        or not _sha(artifact_sha256)
    ):
        return False
    artifact_path = job_dir / artifact_name
    try:
        return (
            artifact_path.is_file()
            and not artifact_path.is_symlink()
            and hashlib.sha256(artifact_path.read_bytes()).hexdigest() == artifact_sha256
        )
    except OSError:
        return False


def valid_receipt(verification: object, context: ReceiptContext) -> bool:
    if not isinstance(verification, dict):
        return False
    if verification.get("verifier") != RECEIPT_VERIFIER or verification.get("status") != "passed":
        return False
    job_id = verification.get("job_id")
    if not isinstance(job_id, str) or not job_id or "/" in job_id or "\\" in job_id:
        return False
    report_path = context.report_path
    if not _job_report_matches(report_path, verification.get("report_path"), job_id):
        return False
    report_sha256 = verification.get("report_sha256")
    apply_report_sha256 = verification.get("apply_report_sha256")
    if not _sha(report_sha256) or not _sha(apply_report_sha256):
        return False
    try:
        report_bytes = report_path.read_bytes()
    except OSError:
        return False
    if not report_bytes:
        return False
    actual_report_sha = hashlib.sha256(report_bytes).hexdigest()
    if actual_report_sha != report_sha256:
        return False

    task_spec = context.task_spec
    contract = task_spec.review_contract if task_spec is not None else None
    # contract 只来自 task_spec：contract 非 None 蕴含 task_spec 非 None，
    # 并列判定不改变可达分支（task_spec 为 None 时 contract 必为 None，同样返回 False）
    if (
        task_spec is None
        or contract is None
        or verification.get("profile_fingerprint") != contract.profile_fingerprint
    ):
        return False
    source = verification.get("source")
    if not isinstance(source, dict) or not isinstance(source.get("path"), str):
        return False
    source_sha256 = source.get("sha256")
    if not _sha(source_sha256):
        return False
    if not any(
        entry.path == source["path"] and entry.sha256 == source_sha256
        for entry in task_spec.attachment_refs
    ):
        return False
    return _valid_apply_report(
        report_path,
        expected_sha256=apply_report_sha256,
        report_sha256=report_sha256,
        source_sha256=source_sha256,
        contract=contract,
    )


def renderer_available() -> bool:
    return True


__all__ = ["valid_receipt", "renderer_available"]
