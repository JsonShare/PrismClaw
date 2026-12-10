"""stream — stream_llm（LLM 流式调用 + usage 埋点）。

由 ``build_loop_config`` 绑定为 ``StreamPort.stream_llm``。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time as _time
from collections.abc import AsyncIterator
from typing import Any

from prismclaw.engine.execution.loop.runtime import LoopRuntime
from prismclaw.engine.execution.loop.types import RunLoopState
from prismclaw.schema.session.projection import SessionProjectionEngine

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
        DirectiveAudience,
    )
    from prismclaw.engine.execution.control.budget import (
        render as _render_directives,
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
    for _d in _render_directives(
        _decision,
        audience=DirectiveAudience.USER,
        context_advisory=_context_advisory(rt, state),
    ):
        _append_system_directive(state, _d.text, reason=_d.scope)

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
            _recovered = await _try_overflow_recovery(rt, state)
            if _recovered:
                rt.overflow_recovered = True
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
                from prismclaw.engine.execution.query._turn_helpers import log_turn_token_usage

                log_turn_token_usage(
                    logger_=logger,
                    iteration=state.perf.llm_calls,
                    telemetry=_pt.preflight.compute_turn_telemetry(),
                    usage=_usage,
                    history_budget=_pt.history_budget,
                    history_compaction_count=(
                        SessionProjectionEngine(rt.tree).history_compaction.get_count()
                        if rt.tree is not None
                        else 0
                    ),
                    tools_tokens=_pt.tools_wire_tokens,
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
) -> bool:
    """context_overflow 时尝试强制压缩。

    返回 True 表示压缩成功（树已更新，下轮 prepare 从压缩后的树重建）；
    返回 False 表示压缩失败或不可用，调用方应保留原 LLMStreamError 终态。

    只调一次（由 rt.overflow_recovered 守卫）。
    """
    prepared = state.prepared_turn
    if prepared is None:
        logger.warning("overflow recovery: prepared_turn is None, cannot recover")
        return False

    try:
        from prismclaw.engine.compression.history_compaction import (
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

    try:
        outcome = await recover_from_context_overflow(
            deps=rt.deps,
            tree=state.tree,
            request=rt.request,
            query_loop_state=prepared.query_loop_state,
            compression_runtime=snapshot.compression_runtime,
            history_budget=prepared.history_budget,
            abort_event=rt.abort_event,
        )
    except Exception:
        logger.warning("overflow recovery: compaction raised", exc_info=True)
        return False

    if outcome is None or not getattr(outcome, "ok", False):
        logger.warning(
            "overflow recovery: compaction not ok outcome=%s",
            getattr(outcome, "error_code", outcome),
        )
        return False

    logger.info(
        "overflow recovery: compaction succeeded compacted=%s, restarting turn",
        getattr(outcome, "compacted", False),
    )
    return True


# ---------------------------------------------------------------------------
# 运行时指令注入
# ---------------------------------------------------------------------------


def _context_advisory(rt: LoopRuntime, state: RunLoopState) -> str | None:
    """上下文窗口占用超过警告阈值时，产出 advisory 文本；否则返回 None。

    阈值判定复用 ``_soft_budget.evaluate_soft_budget``，渲染复用
    ``render_budget_warning``（模板可被运维覆盖）。纯状态驱动：每轮按当前
    占用率重算，不设一次性 flag——上下文越满越应该提醒，而不是只提醒一次。
    """
    _pt = state.prepared_turn
    if _pt is None or _pt.preflight is None:
        return None
    _tokens = int(_pt.preflight.history_tokens or 0)
    _budget = int(_pt.history_budget or 0)
    if _tokens <= 0 or _budget <= 0:
        return None
    try:
        _safety = rt.deps.config.context.compaction.safety
        _sb_cfg = _safety.soft_budget
        if not _safety.enable_soft_budget or _sb_cfg is None:
            return None
        from prismclaw.engine.compression._soft_budget import (
            evaluate_soft_budget,
            render_budget_warning,
        )

        _verdict = evaluate_soft_budget(
            token_usage=_tokens,
            effective_window=_budget,
            soft_budget=_sb_cfg,
        )
        if not _verdict.should_warn:
            return None
        return render_budget_warning(_verdict, soft_budget=_sb_cfg)
    except Exception as exc:
        logger.debug("context_advisory.skipped err=%s", exc)
        return None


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
