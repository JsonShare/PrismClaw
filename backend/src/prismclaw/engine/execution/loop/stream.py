"""stream — stream_llm（LLM 流式调用 + usage 埋点）。

由 ``build_loop_config`` 绑定为 ``StreamPort.stream_llm``。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time as _time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from prismclaw.engine.execution.loop.runtime import LoopRuntime
from prismclaw.engine.execution.loop.types import RunLoopState
from prismclaw.schema.session.projection import SessionProjectionEngine

if TYPE_CHECKING:
    from prismclaw.engine.execution.control.budget import BudgetDecision

logger = logging.getLogger(__name__)

# 流内 timeout 错误码 → 终态码。只对墙钟类落非 DONE 终态：
# - budget_timeout：预算墙钟（pipeline 的 cap_s / run 硬截止）
# - timeout：provider / idle 超时（也是终态，但不是预算耗尽）
_TIMEOUT_TERMINAL_BY_WIRE_CODE: dict[str, str] = {
    "budget_timeout": "budget_seconds",
    "timeout": "timeout",
}


async def stream_llm(
    rt: LoopRuntime,
    state: RunLoopState,
) -> AsyncIterator[Any]:
    """LLM 流式调用。保留已有模块 call_llm_stream_with_outcome()。"""
    from prismclaw.engine.execution.control.budget import (
        BudgetPhase,
        BudgetState,
    )
    from prismclaw.engine.execution.dispatch.pipeline import (
        LLMStreamError,
        LLMStreamResult,
        LLMStreamRetry,
        PipelineParams,
        _OutcomeHolder,
        call_llm_stream_with_outcome,
    )
    from prismclaw.engine.foundation.runtime_util import (
        remaining_run_seconds as _remaining_run_seconds,
    )
    from prismclaw.schema.content.streaming import ErrorEvent

    rt.run_state.loop_state.steps_spent += 1
    _remaining_run = _remaining_run_seconds(rt.run_deadline_s, rt.run_started)

    state.frame.llm_start_monotonic = _time.monotonic()

    if state.prepared_turn is None:
        logger.error(
            "stream_llm: state.prepared_turn is None — prepare_next_turn did not write it",
        )
        state.llm_outcome = LLMStreamError(
            error_event=ErrorEvent(error_code="internal", message="prepared_turn is None"),
        )
        return

    from prismclaw.engine.execution.control.budget import clock_now_for_origin

    _decision = rt.budget_policy.evaluate(
        BudgetState.of(rt.run_state.loop_state),
        phase=BudgetPhase.STREAM,
        now=clock_now_for_origin(rt.run_started),
    )
    _cap_s = _decision.per_call_cap_s or 0.0

    # ── 运行时指令：预算信号 + 上下文预算，统一经 directives.render ──
    # 只进 system、仅本次请求；last_turn 压制其它 advisory（含上下文），
    # 由 render 保证强度一致。全部状态驱动，不设一次性 flag。
    _inject_directives(state, _decision, _context_advisory(rt, state))

    _pipeline_params = PipelineParams(
        prepared_turn=state.prepared_turn,
        effective_model=rt.effective_model or "",
        remaining_run=_remaining_run,
        run_deadline_s=rt.run_deadline_s,
        run_started=rt.run_started,
        traj_turn_counter=rt.traj_scope.turn_counter if rt.traj_scope is not None else 0,
        iteration_pre_advance=state.perf.llm_calls,
        abort_event=rt.abort_event,
        max_idle_retries=1,
        cap_s=_cap_s,
        is_last_turn=_decision.last_turn,
    )
    holder = _OutcomeHolder()
    try:
        async for event in call_llm_stream_with_outcome(rt, _pipeline_params, _outcome=holder):
            yield event
    except asyncio.CancelledError:
        state.llm_outcome = holder.outcome
        await _persist_partial_text(rt, holder.outcome)
        # 这是外壳/调用方取消，不是 BudgetPolicy 的 hard_seconds 裁决；
        # 不调用 terminate 写 budget_seconds，也不伪装成完成。
        from prismclaw.engine.execution.control.kernel import TerminalReason

        rt.terminated_by = TerminalReason.ABORTED
        raise
    state.llm_outcome = holder.outcome

    if isinstance(holder.outcome, LLMStreamError):
        # context_overflow 可能压缩后重发；恢复成功前不落失败草稿。
        if holder.outcome.error_event.error_code != "context_overflow":
            await _persist_partial_text(rt, holder.outcome)

    # 流内墙钟超时只产出 ErrorEvent，不经内核裁决，agent_loop 会直接
    # yield 它并 return。若不在此处补终态副作用，terminated_by 会停在 DONE
    # （被遥测当成目标达成）、任务也不落 blocked。按错误码精确区分来源：
    # - budget_timeout：预算墙钟（cap_s / run 硬截止）→ budget_seconds
    # - timeout：provider / idle 超时 → timeout（非预算，不得记为预算耗尽）
    if isinstance(holder.outcome, LLMStreamError):
        from prismclaw.engine.execution.control.kernel import TerminalReason

        _wire_code = holder.outcome.error_event.error_code
        _budget_code = _TIMEOUT_TERMINAL_BY_WIRE_CODE.get(_wire_code)
        if _budget_code is not None:
            from prismclaw.engine.execution.loop import terminal as _terminal

            # budget_timeout 只用于内部分流；对前端的 wire 码统一归为 timeout
            # （前端已知的软着陆码），避免新码漏判而把软收尾渲染成硬错误。
            if _wire_code == "budget_timeout":
                holder.outcome.error_event.error_code = "timeout"
            await _terminal.terminate(
                rt,
                state,
                _budget_code,
                message=rt.terminal_messages.get(_budget_code),
                terminated_by=TerminalReason(_budget_code),
            )
        elif _wire_code == "aborted":
            from prismclaw.engine.execution.loop import terminal as _terminal

            await _terminal.terminate(
                rt,
                state,
                "aborted",
                message=rt.terminal_messages.get("aborted"),
                terminated_by=TerminalReason.ABORTED,
            )

    # ── 上下文溢出恢复：只重试一次 ──
    # provider_resolver.classify_error 把 prompt-too-long 归为 context_overflow。
    # 此前该错误码无人消费（直接终态）。此处尝试强制压缩后重跑本回合；
    # 第二次 overflow 直接终态，避免无限压缩循环。
    if isinstance(holder.outcome, LLMStreamError):
        _err_code = holder.outcome.error_event.error_code
        if _err_code == "context_overflow" and not rt.overflow_recovered:
            # 一次性许可先置位再尝试：失败也是终态，绝不第二次调用压缩。
            # 是否真能续跑由 recover_from_context_overflow 的 retry_after 决定
            # （静默形态会压缩但允许不续跑）。
            rt.overflow_recovered = True
            _recovered = await _try_overflow_recovery(rt, state, holder.outcome)
            if _recovered:
                state.llm_outcome = LLMStreamRetry(reason="compression_restart")
                return
            await _persist_partial_text(rt, holder.outcome)

    if isinstance(holder.outcome, LLMStreamResult):
        state.llm_response = holder.outcome.response
        _usage = getattr(holder.outcome.response, "usage", None)
        if _usage is not None:
            state.ledger.total_input_tokens += getattr(_usage, "input_tokens", 0) or 0
            state.ledger.total_output_tokens += getattr(_usage, "output_tokens", 0) or 0
            state.ledger.total_cache_creation_tokens += (
                getattr(_usage, "cache_creation_input_tokens", 0) or 0
            )
            state.ledger.total_cache_read_tokens += (
                getattr(_usage, "cache_read_input_tokens", 0) or 0
            )
            _turn_input = int(getattr(_usage, "input_tokens", 0) or 0)
            _turn_cache_read = int(getattr(_usage, "cache_read_input_tokens", 0) or 0)
            if _turn_input > 0:
                logger.info(
                    "turn_cache_hit cache_read=%d input=%d cache_hit_ratio=%.3f",
                    _turn_cache_read,
                    _turn_input,
                    _turn_cache_read / _turn_input,
                )
            _snapshot = state.snapshot
            if _snapshot is not None:
                with contextlib.suppress(Exception):
                    _snapshot.compression_runtime.last_prompt_tokens = getattr(
                        _usage, "input_tokens", None
                    )
            _pt = state.prepared_turn
            if _pt is not None and _pt.preflight is not None:
                from prismclaw.engine.compression.budget_telemetry import record_drift
                from prismclaw.engine.execution.query._turn_helpers import (
                    log_turn_token_usage,
                    prompt_token_estimate,
                )

                _telemetry = _pt.preflight.compute_turn_telemetry()
                log_turn_token_usage(
                    logger_=logger,
                    iteration=state.perf.llm_calls,
                    telemetry=_telemetry,
                    usage=_usage,
                    history_budget=_pt.history_budget,
                    history_compaction_count=(
                        SessionProjectionEngine(rt.tree).history_compaction.get_count()
                        if rt.tree is not None
                        else 0
                    ),
                    tools_tokens=_pt.tools_wire_tokens,
                )
                # 估算 vs 实测只发指标：不动 h、不动阈值、
                # 不回写 ResolvedBudget，压缩判定完全看不到 usage。
                record_drift(
                    model=rt.effective_model or "",
                    estimate=prompt_token_estimate(
                        _telemetry, tools_tokens=_pt.tools_wire_tokens
                    ),
                    actual=_turn_input,
                )
            # ── 静默 / 填满溢出 ──
            # 这两种形态的请求都是「正常结束」的：证据只在 usage + finish_reason
            # 里，异常路径（context_overflow）拿不到，因此只能在这里判。
            await _compact_silent_overflow(
                rt,
                state,
                holder.outcome.response,
                actual_tokens=_turn_input + _turn_cache_read,
            )


async def _persist_partial_text(rt: LoopRuntime, outcome: Any) -> None:
    """把失败前已收到的正文落为未完成 assistant 消息，绝不标记 complete。

    流式 TextChunk 已实时发给客户端，这里只补持久化，不重新 yield，避免重复。
    持久化失败只记录日志，不覆盖原始 LLM 错误或阻断唯一终态收敛。
    """
    text = str(getattr(outcome, "partial_text", "") or "").strip()
    if not text or rt.tree is None:
        return
    try:
        from prismclaw.engine.execution.dispatch.response_handling import (
            append_assistant_response,
        )
        from prismclaw.engine.execution.loop.tree_writer import _append

        error_event = getattr(outcome, "error_event", None)
        error_code = getattr(error_event, "error_code", "llm_error")
        if error_code == "budget_timeout":
            timeout_source = "kernel_budget"
            terminal_reason = "budget_seconds"
        elif error_code == "timeout":
            timeout_source = "provider_or_idle"
            terminal_reason = "timeout"
        elif error_code in {"aborted", "cancelled"}:
            timeout_source = "cancellation"
            terminal_reason = "aborted"
        else:
            timeout_source = "llm_error"
            terminal_reason = error_code
        await append_assistant_response(
            deps=rt.deps,
            tree=rt.tree,
            append_entry=_append,
            text=text,
            metadata={
                "complete": False,
                "interrupted": True,
                "partial": True,
                "status": "partial",
                "phase": getattr(outcome, "phase", "generating"),
                "error_code": error_code,
                "timeout_source": timeout_source,
                "terminal_reason": terminal_reason,
            },
        )
    except Exception:
        logger.warning("persist_partial_text failed", exc_info=True)


# ---------------------------------------------------------------------------
# overflow recovery — context_overflow 时强制压缩恢复
# ---------------------------------------------------------------------------


async def _try_overflow_recovery(
    rt: LoopRuntime,
    state: RunLoopState,
    error: Any,
) -> bool:
    """context_overflow 时尝试强制压缩。

    返回 True 表示压缩成功**且允许续跑**（树已更新，下轮 prepare 从压缩后的
    树重建）；返回 False 表示压缩失败、许可用尽，或该形态压缩后不该续跑
    （静默形态：输入已越过毛窗口，重发只会再超一次），调用方保留原
    LLMStreamError 终态。

    只调一次（由 rt.overflow_recovered 守卫）。续跑模型就是本次出错的模型
    （``rt.effective_model``），不做模型切换——用别的模型的窗口判断本模型的
    溢出只会误伤。
    """
    prepared = state.prepared_turn
    if prepared is None:
        logger.warning("overflow recovery: prepared_turn is None, cannot recover")
        return False

    try:
        from prismclaw.engine.compression.history_compaction import (
            OverflowSignal,
            recover_from_context_overflow,
        )

    except Exception:
        logger.warning(
            "overflow recovery: recover_from_context_overflow unavailable",
            exc_info=True,
        )
        return False

    if state.tree is None:
        logger.warning("overflow recovery: session tree unavailable")
        return False

    snapshot = state.snapshot
    if snapshot is None:
        logger.warning("overflow recovery: run snapshot unavailable")
        return False

    error_event = getattr(error, "error_event", None)
    model = rt.effective_model or ""
    signal = OverflowSignal(
        model=model,
        error_message=getattr(error_event, "message", "") or "",
    )

    preparation = prepared.compression_preparation
    try:
        outcome = await recover_from_context_overflow(
            deps=rt.deps,
            tree=state.tree,
            request=rt.request,
            query_loop_state=prepared.query_loop_state,
            compression_runtime=snapshot.compression_runtime,
            resolved_budget=prepared.resolved_budget,
            abort_event=rt.abort_event,
            signal=signal,
            model=model,
            # 没有压缩策略时回到本轮预算的 keep_recent：两者本就是同一个窗口的
            # 两种来源，缺一侧不应把整轮打成异常。
            keep_recent_tokens=(
                preparation.compaction_policy.keep_recent_tokens
                if preparation is not None and preparation.compaction_policy is not None
                else prepared.resolved_budget.keep_recent
            ),
        )
    except Exception:
        logger.warning("overflow recovery: compaction raised", exc_info=True)
        return False

    if not outcome.retry_after:
        logger.warning(
            "overflow recovery: no retry form=%s code=%s compacted=%s",
            outcome.overflow_form,
            outcome.error_code,
            outcome.compacted,
        )
        return False

    logger.info(
        "overflow recovery: compaction succeeded form=%s, restarting turn",
        outcome.overflow_form,
    )
    return True


async def _compact_silent_overflow(
    rt: LoopRuntime,
    state: RunLoopState,
    response: Any,
    *,
    actual_tokens: int,
) -> None:
    """成功响应暴露的静默 / 填满溢出：压缩，但**绝不重发**。

    两形态的请求都是正常结束的，证据只在 usage + ``finish_reason`` 里，
    异常路径（``context_overflow``）拿不到：

    - ``silent``：正常 stop，但 input+cache_read 已越过毛窗口——下一个回合
      必然撑爆。
    - ``filled``：``length`` 且输出 0 token、输入贴近窗口——输出被输入挤没了。

    两者都只压缩不重发：重发同一请求只会再撞一次同样的墙。因此走
    ``try_compaction``（post_run 闸），而不是 ``recover_from_context_overflow``
    ——后者会消耗溢出续跑许可并允许重发，那是 error 形态的语义。

    不设一次性 flag：判据本身是 usage 证据，压完就不再成立；万一压不动，
    会话级配额（MAX_COMPACTIONS_PER_SESSION）兜底，不会无限压。
    """
    prepared = state.prepared_turn
    snapshot = state.snapshot
    if prepared is None or state.tree is None or snapshot is None:
        return
    if actual_tokens <= 0:
        # 没有真实 usage 就没有证据。不用 0 兜底造一个 "none"。
        return

    from prismclaw.engine.compression.history_compaction import (
        OVERFLOW_FORM_FILLED,
        OVERFLOW_FORM_SILENT,
        OverflowSignal,
        classify_overflow,
        try_compaction,
    )
    from prismclaw.engine.compression.state_store import COMPACTION_GATE_POST_RUN

    model = rt.effective_model or ""
    # 窗口取本轮预算对象：resolved_budget.window 就是 w 的唯一真值。
    # 回 registry 再查一次模型能力会与预算脱钩——自定义/覆写场景下两者可以不同。
    window = prepared.resolved_budget.window
    form = classify_overflow(
        OverflowSignal(
            model=model,
            stop_reason=response.finish_reason,
            input_tokens=actual_tokens,
            output_tokens=int(response.usage.output_tokens or 0),
        ),
        window=window,
    )
    if form not in (OVERFLOW_FORM_SILENT, OVERFLOW_FORM_FILLED):
        return

    preparation = prepared.compression_preparation
    policy = preparation.compaction_policy if preparation is not None else None
    outcome = await try_compaction(
        deps=rt.deps,
        tree=state.tree,
        request=rt.request,
        query_loop_state=prepared.query_loop_state,
        compression_runtime=snapshot.compression_runtime,
        resolved_budget=prepared.resolved_budget,
        abort_event=rt.abort_event,
        force=True,
        gate=COMPACTION_GATE_POST_RUN,
        reason="over_window",
        will_retry=False,
        keep_recent_tokens=(
            policy.keep_recent_tokens
            if policy is not None
            else prepared.resolved_budget.keep_recent
        ),
    )
    logger.warning(
        "post-run overflow compaction: form=%s ok=%s compacted=%s code=%s (no resend)",
        form,
        outcome.ok,
        outcome.compacted,
        outcome.error_code,
    )


# ---------------------------------------------------------------------------
# 运行时指令注入
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _ContextAdvisory:
    """上下文预算 advisory：正文 + 产出它时的占用率。

    占用率必须跟着正文一起走到写入点：软预算的两个指标（占用率直方图 /
    注入计数）只能在**真正写进 system 之后**发，而那时已经拿不到 verdict 了。
    """

    text: str
    ratio: float


def _context_advisory(rt: LoopRuntime, state: RunLoopState) -> _ContextAdvisory | None:
    """上下文窗口占用超过警告阈值时，产出 advisory；否则返回 None。

    占用率 = **整轮 prompt** token / ``effective_window``（毛窗口 − 输出预留），
    与 ``history_compaction.try_compaction`` 的 soft-budget 判定是同一个量：
    ``SOFT_BUDGET_WARNING_RATIO`` / ``SOFT_BUDGET_TERMINATE_RATIO`` 是一组比例，只有分子分母都对上才
    可比。整轮 prompt = 历史段实测 + 实测壳长 + 工具 schema 线上开销；历史段
    占用率（分母 h）是另一个量，用它套这组阈值会让百分比文案失真。

    壳长取 ``resolved_budget.shell`` 而非 ``s_budget``：本函数由
    ``stream_llm`` 调用，此时 ``state.prepared_turn`` 已由
    ``PreRequestPipeline`` 构出，其预算对象来自
    ``context_preparation`` 的 ``zone_complete(shell=min(s_budget, 实测冻结段))``
    （静态壳构建后立刻收口），所以 ``shell`` 是实测值、不可能为 0。

    阈值判定复用 ``_soft_budget.evaluate_soft_budget``，渲染复用
    ``render_budget_warning``（正文随包发布）。纯状态驱动：每轮按当前
    占用率重算，不设一次性 flag——上下文越满越应该提醒，而不是只提醒一次。
    """
    _pt = state.prepared_turn
    if _pt is None or _pt.preflight is None:
        return None
    _history_tokens = int(_pt.preflight.history_tokens or 0)
    if _history_tokens <= 0:
        # 没有历史段实测值就没有占用证据。不用 0 兜底造一个 "none"。
        return None
    _safety = rt.deps.config.context.compaction.safety
    if not _safety.enable_soft_budget:
        return None
    from prismclaw.engine.compression._soft_budget import (
        evaluate_soft_budget,
        render_budget_warning,
    )

    _budget = _pt.resolved_budget
    _verdict = evaluate_soft_budget(
        _history_tokens + _budget.shell + _budget.tools_wire,
        _budget.effective_window,
    )
    if not _verdict.should_warn:
        return None
    try:
        return _ContextAdvisory(text=render_budget_warning(_verdict), ratio=_verdict.ratio)
    except Exception as exc:
        # 只有渲染这一步可能因随包正文被改坏而失败；配置读取与判定不设兜底。
        logger.warning("context_advisory.render_failed err=%s", exc)
        return None


def _inject_directives(
    state: RunLoopState,
    decision: BudgetDecision,
    advisory: _ContextAdvisory | None,
) -> None:
    """把本轮指令序列写进 system，并为软预算警告补发指标。

    从 ``stream_llm`` 里抽出来单独成函数，只为让「压制 → 写入 → 记账」这条
    因果链可以被直接验证：``last_turn`` 会把上下文 advisory 整条压掉，system
    形态异常时写入也会返回 False。这两种情况都不算「已注入」，指标就不能发。
    """
    from prismclaw.engine.compression._soft_budget import emit_soft_budget_warning
    from prismclaw.engine.execution.control.budget import (
        CONTEXT_ADVISORY_SCOPE,
        DirectiveAudience,
    )
    from prismclaw.engine.execution.control.budget import (
        render as _render_directives,
    )

    for _d in _render_directives(
        decision,
        audience=DirectiveAudience.USER,
        context_advisory=advisory.text if advisory is not None else None,
    ):
        if not _append_system_directive(state, _d.text, reason=_d.scope):
            continue
        if advisory is not None and _d.scope == CONTEXT_ADVISORY_SCOPE:
            emit_soft_budget_warning(advisory.ratio)


def _append_system_directive(
    state: RunLoopState,
    text: str,
    *,
    reason: str,
    **fields: object,
) -> bool:
    """把运行时指令追加到打包后的 system，返回是否写入。

    system 恒为"单条消息的 content"，因此只有两种形态：
    - str：末尾追加段落
    - list[dict]：追加一个文本块 ``{"type": "text", ...}``（不是消息形状）

    注入发生在 packer 之后，故不重算 PackerFinalDone 的 sha1——那是打包层输出；
    实际发送字节的真值由 ``llm_request_start ... prefix_digest`` 提供。

    不抛异常、不修改 messages（保持 tool_use/tool_result 配对不变量）。
    """
    _pt = state.prepared_turn
    _pr = _pt.preflight.packed_request if _pt is not None and _pt.preflight is not None else None
    _body = text.strip()
    if _pr is None or not _body:
        return False
    _sys = getattr(_pr, "system", None)
    if isinstance(_sys, str):
        _pr.system = _sys.rstrip() + "\n\n" + _body
    elif isinstance(_sys, list):
        _pr.system = [*_sys, {"type": "text", "text": _body}]
    else:
        logger.info(
            "system_directive_skipped reason=%s system_type=%s",
            reason,
            type(_sys).__name__,
        )
        return False
    _extra = " ".join(f"{k}={v}" for k, v in fields.items())
    logger.info(
        "system_directive_applied reason=%s chars=%d%s",
        reason,
        len(_body),
        f" {_extra}" if _extra else "",
    )
    return True
