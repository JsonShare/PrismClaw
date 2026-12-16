"""Build an auditable delivery projection from facts already in the ledger.

The manifest does not infer requested legal artifacts from keywords and does
not treat every unselected team member as missing.  Required items come from
the active explicit CompletionContract.  Member handoffs/artifacts are listed
as executed facts; their self-declared outputs are not promoted to required
deliverables automatically.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from prismclaw.engine.execution.control.completion import ReviewResult
from prismclaw.schema.agent.task_runtime import (
    DeliveryManifest,
    EvidenceRecord,
)

# 需要为「受影响产出」单独记账的等待态：父级要知道哪几份产物卡在等用户输入。
_HANDOFF_WAIT_STATUSES = frozenset({"needs_user_input", "needs_input", "blocked", "cannot_proceed"})


def _bounded(value: object, limit: int = 20) -> list[object]:
    return list(value[:limit]) if isinstance(value, (list, tuple)) else []


def build_delivery_manifest(
    *,
    task_id: str,
    run_id: str | None,
    session_id: str | None,
    evidence: Iterable[EvidenceRecord],
    review: ReviewResult | None = None,
    has_explicit_contract: bool = False,
    terminal_reason: str | None = None,
    decision_verdict: str | None = None,
) -> DeliveryManifest:
    records = tuple(
        record
        for record in evidence
        if record.task_id == task_id
        and (not run_id or record.run_id == run_id)
        and (not session_id or record.session_id == session_id)
    )
    member_runs: list[dict[str, object]] = []
    artifacts: list[dict[str, object]] = []
    questions: list[object] = []
    source_ids: list[str] = []
    counts: Counter[str] = Counter()
    source_attempt_counts: Counter[str] = Counter()
    seen_sources: set[tuple[object, ...]] = set()
    seen_attempts: set[tuple[object, ...]] = set()
    partial_reasons: list[str] = []
    coverage_gaps: list[str] = []

    for record in records:
        if record.origin == "subagent":
            payload = record.delivery_facts
            payload = payload if isinstance(payload, dict) else {}
            files = payload.get("artifacts")
            if isinstance(files, list):
                artifacts.extend(file for file in files if isinstance(file, dict))

        for index, source in enumerate(record.source_evidence):
            identity = (
                source.child_run_id,
                source.child_session_id,
                source.tool_call_id,
                source.request_sha256,
                source.response_sha256,
                source.retrieved_at if not source.tool_call_id else None,
            )
            if identity in seen_sources:
                continue
            seen_sources.add(identity)
            # ID 指向首次出现的账本记录；重复投影不新增 ID。
            source_ids.append(f"{record.evidence_id}:{index}")
            if source.coverage_incomplete:
                coverage_gaps.append("法源检索覆盖不完整：存在未搜索语料，不能宣称全面检索。")
        # 不复用上面的 identity：evidence 是 6 元组、attempt 是 7 元组，
        # 同名会让 mypy 按第一处赋值定死形状。
        for attempt in record.source_attempts:
            attempt_identity = (
                attempt.child_run_id,
                attempt.child_session_id,
                attempt.tool_call_id,
                attempt.tool_name,
                attempt.status,
                attempt.request_sha256,
                attempt.attempted_at if not attempt.tool_call_id else None,
            )
            if attempt_identity in seen_attempts:
                continue
            seen_attempts.add(attempt_identity)
            source_attempt_counts[attempt.status] += 1
            if attempt.status in {"denied", "timeout"}:
                # 不把拒绝/超时推断为“无相关规定”，也不向清单复制错误正文。
                coverage_gaps.append(f"来源工具调用 {attempt.status}，相关内容未取得。")
        listed_paths = {str(item.get("path")) for item in artifacts}
        for path in record.wrote_paths:
            if path in listed_paths:
                continue
            artifacts.append(
                {
                    "path": path,
                    "evidence_id": record.evidence_id,
                    "member_run_id": None,
                    "verified": record.status == "ok",
                    "origin": record.origin,
                }
            )

    from prismclaw.engine.execution.control.member_facts import (
        accepted_handoff_status,
        aggregate_wait_state,
        latest_member_facts,
    )

    # 历史派发的产物与来源仍全部保留；成员当前状态只看各执行单元最新一次，
    # 不能把已修复的拒绝或已回答的追问永久 OR 到本次交付结论上。
    member_runs = latest_member_facts(records)
    for member in member_runs:
        status = member.get("submission_status")
        if isinstance(status, str) and status:
            counts[status] += 1
        reason = member.get("partial_reason")
        if reason:
            partial_reasons.append(str(reason))
        member_questions = member.get("open_questions")
        if status == "accepted" and isinstance(member_questions, list):
            questions.extend(member_questions)
    wait_state = aggregate_wait_state(member_runs)
    needs_input = wait_state == "needs_user_input"
    blocked = wait_state == "blocked"
    scoped_waits = [
        member
        for member in member_runs
        if accepted_handoff_status(member) in _HANDOFF_WAIT_STATUSES
        and member.get("affected_outputs")
    ]
    for member in scoped_waits:
        affected = member.get("affected_outputs")
        outputs = (
            ", ".join(str(item) for item in affected) if isinstance(affected, (list, tuple)) else ""
        )
        partial_reasons.append(
            f"成员 {member.get('agent_name') or member.get('agent_id') or 'unknown'} "
            f"在 {outputs} 上等待补充；其他不受影响输出可继续。"
        )
    blocked_terminal_reasons = {
        "blocked_member",
        "blocked_declared",
        "blocked_tools_denied",
        "blocked_background_job",
    }
    if terminal_reason in blocked_terminal_reasons:
        blocked = True

    # De-duplicate stable identities while preserving first-seen order.
    def dedupe(items: list[dict[str, object]], key: str) -> list[dict[str, object]]:
        seen: set[str] = set()
        output: list[dict[str, object]] = []
        for item in items:
            identity = str(item.get(key) or item.get("task_id") or item)
            if identity in seen:
                continue
            seen.add(identity)
            output.append(item)
        return output[:50]

    # latest_member_facts 已按执行单元去重；persistent 成员的旧 task 也已
    # 被新 task 取代，不能再按 task_id 二次合并。
    artifacts = dedupe(artifacts, "path")
    questions = _bounded(list(dict.fromkeys(str(item) for item in questions)), 30)
    gaps = list(review.describe()) if review is not None else []
    gaps.extend(coverage_gaps)
    gaps.extend(partial_reasons)
    if review is not None:
        # 不能叫 outcome：下面的分支给 outcome 赋的是整体交付状态（str），
        # 循环变量同名会把它污染成 CriterionOutcome。
        for gap_outcome in review.gaps:
            if gap_outcome.status == "unverifiable":
                blocked = True

    if needs_input:
        # 即使文件契约已经通过，只要真实成员交接仍等待用户输入，整体任务
        # 就不能显示 complete_verified；requested_items 保留各项通过事实。
        outcome = "needs_input"
    elif blocked:
        outcome = "blocked"
    elif (
        (review is not None and review.gaps)
        or partial_reasons
        or any(
            member.get("execution_status") not in {None, "completed", "success", "break_flag"}
            or member.get("submission_status") in {"rejected", "not_submitted"}
            or member.get("artifact_status") in {"missing", "unavailable"}
            for member in member_runs
        )
    ):
        outcome = "partial"
    elif decision_verdict == "TERMINATE":
        # 预算、恢复或其他提前终止不是完成申报；即使旧评审曾通过，也不能
        # 在此刻生成 complete_verified。等待/阻塞已在更高优先级返回。
        outcome = "partial"
    elif (
        has_explicit_contract
        and review is not None
        and review.accepted
        and decision_verdict != "TERMINATE"
    ):
        # 没有阻塞/部分失败信号且显式机械契约通过，才显示 complete_verified。
        # coverage_gaps 是来源覆盖警告，保留在 gaps 中但不等同于缺件。
        outcome = "complete_verified"
    elif member_runs or artifacts or source_ids:
        outcome = "partial" if has_explicit_contract else "open"
    else:
        outcome = "open"

    requirement_source = (
        "explicit_contract"
        if has_explicit_contract
        else "member_handoff"
        if member_runs
        else "none"
    )
    requested_items = [
        {
            "criterion": outcome.criterion.describe(),
            "kind": outcome.criterion.kind,
            "target": outcome.criterion.target,
            "status": outcome.status,
            "evidence_ids": list(outcome.evidence_ids),
        }
        for outcome in (review.outcomes if review is not None else ())
    ]
    return DeliveryManifest(
        task_id=task_id,
        run_id=run_id,
        session_id=session_id,
        requirement_source=requirement_source,
        outcome=outcome,
        terminal_reason=terminal_reason,
        requested_items=requested_items,
        selected_members=member_runs,
        final_artifact_refs=artifacts,
        source_evidence_ids=list(dict.fromkeys(source_ids))[:100],
        source_attempt_counts=dict(sorted(source_attempt_counts.items())),
        open_questions=questions,
        gaps=list(dict.fromkeys(gaps))[:50],
        submission_counts=dict(counts),
    )


def compact_delivery_for_parent(manifest: DeliveryManifest) -> dict[str, object]:
    """Small Lead-facing projection; full records remain in root evidence."""
    return {
        "outcome": manifest.outcome,
        "requirement_source": manifest.requirement_source,
        "members": len(manifest.selected_members),
        "accepted": manifest.submission_counts.get("accepted", 0),
        "rejected": manifest.submission_counts.get("rejected", 0),
        "artifacts": len(manifest.final_artifact_refs),
        "sources": len(manifest.source_evidence_ids),
        "source_attempts": dict(manifest.source_attempt_counts),
        "gaps": manifest.gaps[:5],
        "open_questions": manifest.open_questions[:5],
    }


def workspace_relative(path: str | Path, workspace: str | Path) -> str | None:
    try:
        return Path(path).resolve().relative_to(Path(workspace).resolve()).as_posix()
    except (OSError, ValueError):
        return None
