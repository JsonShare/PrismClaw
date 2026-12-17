"""无工具回合治理：把「模型停止调用工具」翻译成完成内核的一次裁决。

本模块只做三件事：

* 空答复 / 纯推理的重试（响应质量，不属完成判定）；
* 调用 ``CompletionKernel.decide`` 得到唯一裁决；
* 把裁决落成副作用（审查留痕、完成 mutation、驱动提醒、终态事件）。

终止权威不在这里：``CompletionKernel`` 是唯一决策者，本模块不重新判断
「是否完成」，也不再有第二套计数器。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from prismclaw.engine.compression.fact_sheet import load_fact_sheet
from prismclaw.engine.execution.control.completion import (
    CompletionContract,
    build_review_record,
)
from prismclaw.engine.execution.control.kernel import (
    CompletionKernel,
    CompletionState,
    Decision,
    TerminalReason,
)
from prismclaw.engine.execution.loop.runtime import LoopRuntime
from prismclaw.engine.execution.loop.terminal import record_review_outcome
from prismclaw.engine.execution.loop.tree_writer import (
    _persist_session_memory_snapshot,
)
from prismclaw.engine.execution.skills.skill_dispatch import _append_control_message_override
from prismclaw.engine.execution.state.task_persistence import (
    _build_runtime_mutation_patch,
    _build_task_terminal_mutation,
    _evaluate_and_apply_task_mutation,
    _new_task_mutation,
    _set_resume_boundary,
)
from prismclaw.schema.agent.session import ProjectionInputMessage, SystemReminderProjection
from prismclaw.schema.shared.model_path import to_model_path
from prismclaw.schema.shared.sanitize_injection import sanitize_before_context_injection

if TYPE_CHECKING:
    from prismclaw.engine.execution.control.completion import ReviewResult
    from prismclaw.engine.execution.control.kernel import LoopEvent
    from prismclaw.engine.execution.query.pre_request_pipeline import PreparedTurn
    from prismclaw.engine.task_profile.service import TaskResponsePolicy
    from prismclaw.schema.agent.task_runtime import (
        EvidenceRecord,
        ReviewDecisionRecord,
        TaskRuntimeState,
    )
    from prismclaw.schema.content.streaming import Done
    from prismclaw.schema.llm.types import LLMResponse
    from prismclaw.schema.session import SessionTree

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# No-tool turn governance result
# ---------------------------------------------------------------------------


@dataclass
class NoToolGovernanceResult:
    """内核裁决 + 调用方需要落地的副作用。

    ``decision`` 的 verdict 决定骨架动作；``appended_messages_override``
    仅在继续执行时由调用方写到 ``state.pending_messages``；``done_event``
    仅在受理完成时非空；``terminal_code`` 非空时由调用方走统一终态副作用
    （``_terminate``），本模块不自行落终态。
    """

    decision: Decision
    appended_messages_override: list[ProjectionInputMessage] | None = None
    done_event: Done | None = None
    terminal_code: str | None = None
    terminal_message: str | None = None
    terminated_by: TerminalReason | None = None
    review_decision_id: str | None = None


# ---------------------------------------------------------------------------
# Partial answer — 预算耗尽时的阶段性答复
# ---------------------------------------------------------------------------


def build_partial_answer(
    *,
    tree: SessionTree,
    evidence_ledger: list[EvidenceRecord],
    task_id: str,
    run_id: str,
    session_id: str,
    completion_state: CompletionState,
    reason_code: str = "budget_tool_calls",
) -> str:
    """构造工具预算耗尽时的阶段性答复（纯函数：不调 LLM、不读模型答复）。

    只消费当前 task/run 的工具证据、同一份完成状态与 Fact Sheet。
    用户可见路径经 ``to_model_path`` 折叠，事实值经 L3 脱敏；输入为空时
    仍返回确定性的非空文本。
    """
    facts = load_fact_sheet(tree)
    evidence = [ev for ev in evidence_ledger if ev.task_id == task_id and ev.run_id == run_id]

    def _display_path(path: str) -> str:
        folded = to_model_path(path)
        # to_model_path 对未知前缀原样返回；仍为绝对路径时只留文件名，
        # 避免把宿主目录结构暴露给最终用户。
        return Path(folded).name if Path(folded).is_absolute() else folded

    blocked_by_job = reason_code == TerminalReason.BLOCKED_BACKGROUND_JOB
    headline = (
        "阶段性结论：后台写入尚未确认终态，任务不能判定完成；以下为当前已取得的结果。"
        if blocked_by_job
        else "阶段性结论：工具调用预算已耗尽，任务尚未完成，以下为当前已取得的阶段性结果。"
    )
    lines = [headline, "工具执行汇总："]
    grouped: dict[str, dict[str, int]] = {}
    artifacts: list[str] = []
    for ev in evidence:
        counts = grouped.setdefault(ev.tool_name, {"ok": 0, "error": 0})
        counts[ev.status] += 1
        artifacts.extend(_display_path(path) for path in ev.wrote_paths)
    if grouped:
        for tool_name in sorted(grouped):
            counts = grouped[tool_name]
            lines.append(f"- {tool_name}：成功 {counts['ok']} 次，失败 {counts['error']} 次")
    else:
        lines.append("- 本任务尚无已记录的工具调用。")

    lines.append("实际产物与验收：")
    unique_artifacts = list(dict.fromkeys(artifacts))
    lines.extend(f"- {path}" for path in unique_artifacts)
    if not unique_artifacts:
        lines.append("- 尚无已记录的产物路径。")
    review = completion_state.last_review
    if review is not None:
        gaps = review.gaps
        lines.append(f"- 最近完成评审：{'存在未满足项' if gaps else '机械检查已满足'}")
        for gap in gaps[:8]:
            target = gap.criterion.target
            detail = gap.code
            if target:
                detail += f"：{_display_path(target)}"
            lines.append(f"  - 未满足：{detail}")

    fact_lines: list[str] = []
    for key in sorted(facts):
        value = facts[key]
        if value == "VOID":
            continue
        sanitized, _ = sanitize_before_context_injection(
            str(value), layer="L3", source="fact_sheet"
        )
        fact_lines.append(f"- {key}：{sanitized}")
    lines.append("已记录病例事实（Fact Sheet；为空不代表没有产物或验收记录）：")
    lines.extend(fact_lines)
    if not fact_lines:
        lines.append("- Fact Sheet 暂无条目；请以上述实际产物、证据与验收状态为准。")

    if blocked_by_job:
        lines.append("后台作业：")
        jobs = completion_state.unsettled_write_jobs_for(run_id=run_id, session_id=session_id)
        for job in jobs:
            lines.append(f"- {job.job_id}：{job.status}（{job.kind}）")
        lines.append("未覆盖项：后台写入仍在执行或运行时失联，目标文件是否完整尚未确认。")
    else:
        lines.append("未覆盖项：工具调用预算耗尽，无法继续取证，尚不能确认全部完成要求已满足。")
    lines.append(
        "下一步：先核对后台进程与目标文件，再继续未覆盖部分；不要把未确认文件当作最终交付。"
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Goal driving prompt
# ---------------------------------------------------------------------------

_EMPTY_RESPONSE_HEADLINES = {
    "empty": "本次回合没有产生可见答复，任务尚未完成。",
    "reasoning": "本次回合只产生了内部推理，没有可见答复，任务尚未完成。",
    "tool_markup": (
        "本次回合把工具调用写成了纯文本标记（<|DSML|tool_calls>…），"
        "工具并未真正执行，任务尚未完成。"
    ),
}

_GAP_HEADLINE = "完成申报未获受理：机械可核对项仍有缺口。"


def _build_goal_drive_prompt(
    *,
    contract: CompletionContract | None,
    headline: str,
    gaps: tuple[str, ...] = (),
    review_contract: object | None = None,
) -> str:
    """驱动文案：携带完成要求与缺口，取代静态 repair/retry 文案。

    完成要求来自冻结的完成契约准则，保证模型自评看到的要求与事后
    逐条核对的要求是同一组。
    """
    lines = ["[Goal Review]", headline]
    if contract is not None and contract.criteria:
        anchor_lines = ["完成要求（逐条满足才算完成）："]
        anchor_lines.extend(f"- {criterion.describe()}" for criterion in contract.criteria)
        anchors = "\n".join(anchor_lines)
    else:
        anchors = "本次请求无需机械产物，给出实质答复即可。"
    lines.append(anchors)
    if gaps:
        lines.append("未满足项：")
        lines.extend(f"- {gap}" for gap in gaps)
    if review_contract is not None:
        lines.append(
            "当前文档审阅任务必须调用 submit_document_review 生成报告和有效回执；"
            "不要用正文声称完成，也不要自行写 outbox。"
        )
    lines.append("请继续执行并补齐上述项，真正达成后再给出最终答复。")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# No-tool turn governance
# ---------------------------------------------------------------------------


async def evaluate_no_tool_governance(
    rt: LoopRuntime,
    *,
    response: LLMResponse,
    event: LoopEvent,
    kernel: CompletionKernel,
    response_policy: TaskResponsePolicy,
    prepared_turn: PreparedTurn,
    total_input_tokens: int,
    total_output_tokens: int,
    total_cache_creation_tokens: int,
    total_cache_read_tokens: int,
) -> NoToolGovernanceResult:
    """对无工具回合执行一次裁决。

    顺序即优先级：

    1. 空答复 / 纯推理且未超上限 → 重试（响应质量问题，非完成判定）；
    2. 空答复 / 纯推理已超上限 → ``no_response_exhausted`` 硬边界终态；
    3. 其余交内核：无契约 → ``complete_open``；有契约 → 准则逐条评估。
    """
    from prismclaw.engine.execution.dispatch.response_handling import (
        append_assistant_response,
        complete_no_tool_turn,
        decide_no_tool_turn,
    )
    from prismclaw.engine.execution.dispatch.turn_utils import strip_noise
    from prismclaw.engine.execution.loop.tree_writer import _append
    from prismclaw.engine.toolkit.registry.registry import ToolRegistry

    deps = rt.deps
    request = rt.request
    tree = rt.tree
    task_runtime = rt.task_runtime
    evidence_ledger = rt.evidence_ledger  # 引用语义：append 直接修改 rt 上的同一个 list

    # 工具可用性来自本轮实发工具面减去已冻结工具，不用 final_turn 布尔替代。
    visible_names = {
        name
        for tool in (prepared_turn.tools_for_llm or ())
        if isinstance(tool, dict) and (name := (tool.get("function") or {}).get("name"))
    }
    frozen_names = {
        ToolRegistry.to_llm_name(name)
        for name in (getattr(rt.tool_loop_state, "frozen_tools", ()) or ())
    }
    tools_available = bool(visible_names - frozen_names)
    retry_counts = rt.state_machine.retry_counts_view()

    decision_no_tool = decide_no_tool_turn(
        response=response,
        config=deps.config,
        retry_counts=retry_counts,
        tools_available=tools_available,
        response_policy=response_policy,
    )
    logger.info(
        "no_tool_decision task_id=%s classification=%s action=%s tools_available=%s "
        "retry_counts=%s finalization_hint=%s",
        task_runtime.task_id,
        decision_no_tool.classification,
        decision_no_tool.action,
        decision_no_tool.tools_available,
        retry_counts,
        decision_no_tool.finalization_hint,
    )

    async def _persist_turn_response() -> None:
        """本回合模型答复落树。

        每个完成的 LLM 回合都必须留下 assistant 消息：它是用户所见正文的
        唯一持久来源。受理分支由 ``complete_no_tool_turn`` 负责落树，其余
        分支（重试 / 不受理 / 终止）在此统一落，避免正文只存在于前端流式状态。
        """
        text = strip_noise(response.text or "")
        if not text:
            return
        await append_assistant_response(
            deps=deps,
            tree=tree,
            append_entry=_append,
            text=text,
        )

    # ── 1. 空答复 / 纯推理 / 文本化工具调用的响应质量重试（不属于完成判定） ──
    if decision_no_tool.action == "retry":
        rt.state_machine.record_retry(decision_no_tool.classification)
        await _persist_turn_response()
        drive_prompt = _build_goal_drive_prompt(
            contract=kernel.state.contract,
            headline=_EMPTY_RESPONSE_HEADLINES.get(
                decision_no_tool.classification,
                "任务尚未完成。",
            ),
            review_contract=kernel.state.review_contract,
        )
        return NoToolGovernanceResult(
            decision=Decision("PROCEED", "retry"),
            appended_messages_override=_append_control_message_override(
                None,
                SystemReminderProjection.text_reminder(drive_prompt),
            ),
        )

    # ── 2. 工具可用且重试已用尽仍无可见答复：硬边界终态 ──
    # 工具被冻结时 finalization_hint 非空，不走这个硬终态，交内核裁决。
    if decision_no_tool.finalization_hint is None and decision_no_tool.classification in {
        "empty",
        "reasoning",
        "tool_markup",
    }:
        logger.info(
            "no_tool_exhausted: classification=%s task_id=%s",
            decision_no_tool.classification,
            task_runtime.task_id,
        )
        exhausted_message = (
            "模型多次把工具调用写成纯文本标记而非真正调用工具，任务未完成即终止。"
            if decision_no_tool.classification == "tool_markup"
            else "模型连续多次未产生可见答复，任务未完成即终止。"
        )
        return NoToolGovernanceResult(
            decision=Decision("TERMINATE", TerminalReason.NO_RESPONSE_EXHAUSTED),
            terminal_code="no_response_exhausted",
            terminal_message=exhausted_message,
        )

    # ── 3. 完成内核的唯一裁决 ──
    # 预算收尾/终止回合不等待；其余停手申报给已观察写入一个有界收口窗口。
    if kernel.state.jobs and decision_no_tool.finalization_hint is None:
        from prismclaw.engine.execution.loop.jobs import (
            budget_allows_job_io,
            reconcile_jobs,
        )

        if budget_allows_job_io(rt):
            await reconcile_jobs(rt, wait=True)
    # blocked 申报意图在工具回合写入、在此一次性消费；内核负责判定它是
    # 否成立（未尝试即申报会被拒绝并计入 repairs）。
    tool_ctx = rt.tool_ctx
    block_intent = getattr(tool_ctx, "goal_block_intent", None)
    if block_intent is not None:
        tool_ctx.goal_block_intent = None
    decision = kernel.decide(replace(event, finalization_hint=decision_no_tool.finalization_hint))
    review = kernel.last_review
    if review is None and decision.verdict in {"COMPLETE", "TERMINATE", "REPAIR"}:
        # 无显式契约时内核不做准则评审，但仍需保存 open/needs_input/blocked
        # 的 DeliveryManifest；空 outcomes 不新增任何完成门禁。
        from prismclaw.engine.execution.control.completion import ReviewResult

        review = ReviewResult(())

    # ── 4. 审查留痕（受理与不受理都写，保证自评/留痕同源） ──
    review_evidence_ids: list[str] = []
    terminal_review_record = None
    _gov_p_t0 = time.monotonic()
    if review is not None:
        try:
            (
                task_runtime,
                review_evidence_ids,
                terminal_review_record,
            ) = await _persist_review_record(
                rt,
                task_runtime=task_runtime,
                review=review,
                evidence_ledger=evidence_ledger,
                decision=decision,
            )
        except Exception:
            if decision.verdict != "TERMINATE":
                raise
            # 已决定终止时，审计不可用不能阻止预算/阻断分支落终态；与
            # post 工具回合一致。COMPLETE/REPAIR 不吞持久化失败。
            logger.exception(
                "terminal_review_persist_failed session_id=%s code=%s",
                request.session_id,
                decision.code,
            )
    _review_persist_ms = (time.monotonic() - _gov_p_t0) * 1000
    if _review_persist_ms > 500.0:
        logger.info("gov_persist_timing phase=review total=%.0fms", _review_persist_ms)

    if decision.verdict == "TERMINATE":
        # 工具冻结 + 预算耗尽：模型此时往往只剩空答复或推理草稿，不能用
        # _persist_turn_response 落树。用机械事实拼出非空阶段正文显式落一条
        # assistant，再走统一终态副作用；不落 Done、不做完成 mutation。
        if (
            decision.code == TerminalReason.BUDGET_TOOL_CALLS
            and decision_no_tool.finalization_hint == "budget_exhausted"
        ):
            partial_answer = build_partial_answer(
                tree=tree,
                evidence_ledger=evidence_ledger,
                task_id=task_runtime.task_id,
                run_id=request.request_id or "",
                session_id=request.session_id,
                completion_state=kernel.state,
            )
            await append_assistant_response(
                deps=deps,
                tree=tree,
                append_entry=_append,
                text=partial_answer,
            )
            return NoToolGovernanceResult(
                decision=decision,
                terminal_code=decision.code,
                terminal_message=partial_answer,
                terminated_by=TerminalReason.BUDGET_TOOL_CALLS,
            )
        if decision.code == TerminalReason.BLOCKED_BACKGROUND_JOB:
            partial_answer = build_partial_answer(
                tree=tree,
                evidence_ledger=evidence_ledger,
                task_id=task_runtime.task_id,
                reason_code=decision.code,
                run_id=request.request_id or "",
                session_id=request.session_id,
                completion_state=kernel.state,
            )
            await append_assistant_response(
                deps=deps,
                tree=tree,
                append_entry=_append,
                text=partial_answer,
            )
            return NoToolGovernanceResult(
                decision=decision,
                terminal_code=decision.code,
                terminal_message=partial_answer,
                terminated_by=TerminalReason.BLOCKED,
            )
        await _persist_turn_response()
        if decision.code == TerminalReason.BLOCKED_DECLARED:
            code = block_intent.code if block_intent is not None else "blocked"
            message = (
                block_intent.message if block_intent is not None else "模型申报阻塞且已有执行尝试。"
            )
            logger.info(
                "goal_blocked: code=%s repair_used=%s task_id=%s",
                code,
                kernel.state.repair_used,
                task_runtime.task_id,
            )
            return NoToolGovernanceResult(
                decision=decision,
                terminal_code=code,
                terminal_message=message,
                terminated_by=TerminalReason.BLOCKED,
            )
        if decision.code == TerminalReason.NEEDS_USER_INPUT:
            return NoToolGovernanceResult(
                decision=decision,
                terminal_code=decision.code,
                terminal_message=response.text or "需要补充必要信息后才能继续。",
                terminated_by=TerminalReason.BLOCKED,
            )
        if decision.code == TerminalReason.BLOCKED_MEMBER:
            return NoToolGovernanceResult(
                decision=decision,
                terminal_code=decision.code,
                terminal_message=response.text or "成员报告当前无法继续。",
                terminated_by=TerminalReason.BLOCKED,
            )
        # 预算类 / 修复耗尽：同走统一终态副作用。
        delivery_review = (
            terminal_review_record
            if decision.code == TerminalReason.BLOCKED_NO_PROGRESS
            and terminal_review_record is not None
            else None
        )
        # 交付验收失败时，终态错误必须陈述机械缺口，不能复用模型最终答复。
        # 模型可能在工具全部失败后仍写出“已生成交付物”；把 response.text
        # 放进 delivery_missing 的 message 会让错误事件本身替模型背书。
        delivery_failure_message = None
        if decision.code == TerminalReason.BLOCKED_NO_PROGRESS:
            if terminal_review_record is not None:
                delivery_failure_message = terminal_review_record.reason
            elif review is not None:
                gaps = review.describe()
                delivery_failure_message = (
                    "交付物未通过验收：" + "；".join(gaps)
                    if gaps
                    else "交付物未通过验收，且修复额度已用尽，任务终止。"
                )
            else:
                delivery_failure_message = "交付物未通过验收，且修复额度已用尽，任务终止。"
        return NoToolGovernanceResult(
            decision=decision,
            terminal_code=decision.code,
            terminal_message=delivery_failure_message,
            review_decision_id=delivery_review.decision_id if delivery_review else None,
        )

    # ── 5. 不受理：驱动继续（携带缺口） ──
    if decision.verdict == "REPAIR":
        await _persist_turn_response()
        gaps = tuple(gap.detail or gap.code for gap in decision.gaps)
        if decision.code == "blocked_rejected":
            headline = "阻塞申报暂不受理：尚未执行任何尝试。"
            if block_intent is not None:
                gaps = (*gaps, f"申报理由：{block_intent.code} — {block_intent.message}")
        else:
            headline = _GAP_HEADLINE
        return NoToolGovernanceResult(
            decision=decision,
            appended_messages_override=_append_control_message_override(
                None,
                SystemReminderProjection.text_reminder(
                    _build_goal_drive_prompt(
                        contract=kernel.state.contract,
                        headline=headline,
                        gaps=gaps,
                        review_contract=kernel.state.review_contract,
                    )
                ),
            ),
        )

    # ── 6. 受理完成：公共治理层收尾（终态 mutation + snapshot + memory）──
    review_evidence_ids = []
    if review is not None:
        for outcome in review.outcomes:
            if outcome.status == "met":
                review_evidence_ids.extend(outcome.evidence_ids)
        review_evidence_ids = list(dict.fromkeys(review_evidence_ids))
    # preflight + not tool_calls 路径专用：落最终 assistant message + Done。
    # post 路径内核 COMPLETE 时 assistant 已由 execute_tools 落树，Done 由
    # continue_.py 直接构造（不再调 complete_no_tool_turn 避免重复落树）。
    done_event = await complete_no_tool_turn(
        deps=deps,
        request=request,
        tree=tree,
        session_messages=[
            dict(message)
            for message in prepared_turn.query_loop_state.query_view.source_messages.messages
        ],
        append_entry=_append,
        response_text=response.text,
        usage_totals={
            "input": total_input_tokens,
            "output": total_output_tokens,
            "cache_creation": total_cache_creation_tokens,
            "cache_read": total_cache_read_tokens,
        },
    )
    # 最终答复已落树后才能提交 completed，避免“任务完成但答复丢失”。
    await finalize_completion_core(rt, evidence_ids=review_evidence_ids)
    return NoToolGovernanceResult(
        decision=decision,
        done_event=done_event,
    )


# ---------------------------------------------------------------------------
# finalize_completion_core — 公共治理层收尾
# ---------------------------------------------------------------------------


async def finalize_completion_core(
    rt: LoopRuntime,
    *,
    evidence_ids: list[str],
) -> None:
    """内核裁决 COMPLETE 后的公共治理层收尾。

    被两条路径调用：
    - preflight + not tool_calls → evaluate_no_tool_governance 内部
    - post + contract satisfied → continue_.py 直接调

    统一做终态 mutation（task_runtime → complete）+ snapshot 落库 +
    resume boundary 写入 + memory snapshot。两条路径的差异（是否需要
    complete_no_tool_turn 落 assistant message + Done event）由调用方
    各自处理——post 路径 execute_tools 已落 assistant，不再重复。
    """
    from prismclaw.engine.execution.checkpoint import ResumeBoundary
    from prismclaw.engine.execution.loop.terminal import persist_snapshot_fn
    from prismclaw.engine.execution.state.task_persistence import (
        _evaluate_and_apply_task_mutation,
    )

    deps = rt.deps
    tree = rt.tree
    snapshot = rt.snapshot
    task_runtime = rt.task_runtime
    run_state = rt.run_state
    evidence_ledger = rt.evidence_ledger

    terminal_mutation = _build_task_terminal_mutation(
        task_runtime,
        actor_kind="loop",
        evidence_ids=evidence_ids,
    )
    task_runtime, completion_applied, completion_reason = await _evaluate_and_apply_task_mutation(
        deps=deps,
        tree=tree,
        snapshot=snapshot,
        task_runtime=task_runtime,
        mutation=terminal_mutation,
        evidence_records=evidence_ledger,
    )
    if not completion_applied:
        raise RuntimeError(f"completion mutation rejected after review: {completion_reason}")
    rt.task_runtime = task_runtime
    run_state.current_phase = "finalize_turn"
    _set_resume_boundary(snapshot, boundary=ResumeBoundary.AFTER_TURN_FINALIZE)
    await persist_snapshot_fn(rt)
    await _persist_session_memory_snapshot(
        deps,
        tree,
        session_id=rt.request.session_id,
    )


# ---------------------------------------------------------------------------
# Helpers (factored out from inline closures)
# ---------------------------------------------------------------------------


async def _persist_review_record(
    rt: LoopRuntime,
    *,
    task_runtime: TaskRuntimeState,
    review: ReviewResult,
    evidence_ledger: list[EvidenceRecord],
    decision: Decision | None = None,
) -> tuple[TaskRuntimeState, list[str], ReviewDecisionRecord]:
    """写入 review mutation，返回任务运行时、证据 id 和本次审查记录。"""
    terminal_reason = (
        getattr(decision, "code", None)
        if decision is not None and decision.verdict == "TERMINATE"
        else None
    )
    review_record = build_review_record(
        task_runtime=task_runtime,
        result=review,
        evidence=evidence_ledger,
        source_user_entry_id=rt.request.source_user_entry_id,
        run_id=rt.request.request_id or "",
        session_id=rt.request.session_id,
        has_explicit_contract=rt.completion_state.contract is not None,
        decision_verdict=getattr(decision, "verdict", None),
        terminal_reason=(
            getattr(terminal_reason, "value", None) or str(terminal_reason)
            if terminal_reason is not None
            else None
        ),
    )
    record_review_outcome(rt, review_record)
    review_mutation = _new_task_mutation(
        task_runtime,
        actor_kind="review",
        mutation_type="task.review.record",
        patch=_build_runtime_mutation_patch(task_runtime),
        evidence_ids=list(review_record.evidence_ids),
    )
    task_runtime, applied, reason = await _evaluate_and_apply_task_mutation(
        deps=rt.deps,
        tree=rt.tree,
        snapshot=rt.snapshot,
        task_runtime=task_runtime,
        mutation=review_mutation,
        evidence_records=evidence_ledger,
        review_record=review_record,
    )
    if not applied:
        raise RuntimeError(f"completion review mutation rejected: {reason}")
    # NOTE: rt.tool_ctx.task_runtime 是 ParallelTaskExtras（引擎级运行时容器，
    # 持有 parallel_task_store），不得覆写为 TaskRuntimeState。
    rt.task_runtime = task_runtime
    rt.latest_review_decision = review_record
    return task_runtime, list(review_record.evidence_ids), review_record
