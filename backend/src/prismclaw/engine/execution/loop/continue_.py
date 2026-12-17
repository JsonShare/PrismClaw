"""continue_ — 统一续跑/终态决策（完成控制的唯一出口）。

由 ``build_loop_config`` 绑定为 ``LoopConfig.should_continue``。
所有运行期依赖通过 ``rt: LoopRuntime`` 显式访问，``nonlocal`` 变量
已改为 ``rt`` 属性读写。
"""

from __future__ import annotations

import logging
import time as _time
from dataclasses import replace
from typing import Any

from prismclaw.engine.execution.control.kernel import Decision, LoopEvent, TerminalReason
from prismclaw.engine.execution.loop import terminal as _terminal
from prismclaw.engine.execution.loop._loop_helpers import (
    _build_all_blocked_guidance,
    compute_result_fingerprint,
    compute_tool_signature,
)
from prismclaw.engine.execution.loop.runtime import LoopRuntime
from prismclaw.engine.execution.loop.types import RunLoopState
from prismclaw.schema.content.streaming import ErrorEvent
from prismclaw.schema.llm.types import LLMResponse

logger = logging.getLogger(__name__)


async def should_continue(
    rt: LoopRuntime,
    state: RunLoopState,
    response: LLMResponse | None = None,
    *,
    event: LoopEvent,
) -> Decision:
    """统一续跑/终态决策——完成控制的唯一出口。

    ``event.site`` 声明调用位置（字段而非分支选择器）：

    - ``preflight``（LLM 响应后、工具执行前）：预算 / abort / 无工具
      回合治理（完成申报）。工具循环策略不在此评估。
    - ``all_blocked``（before_tool_call 全拒后）：恢复熔断。
    - ``post``（execute_tools 之后）：record 工具调用观察（唯一写入点）
      + evaluate 工具循环策略。

    完成裁决全权委托 ``completion_kernel``；本函数只把裁决翻译成骨架
    动作。after_tool_call 已写入的终态优先级最高，任何阶段直接短路。
    """
    from prismclaw.engine.foundation.runtime_util import is_abort_set

    if state.terminal_error is not None:
        return Decision("TERMINATE", rt.terminated_by or TerminalReason.ERROR)

    # 台账绑定：内核读的是与 rt/state 同一个 list（append 语义共享）。
    rt.completion_state.ledger = state.ledger.evidence_ledger
    kernel = rt.completion_kernel
    if kernel is None:
        raise RuntimeError("completion_kernel 未装配，无法做续跑裁决")
    _sc_t0 = _time.monotonic()
    _gov_ms = -1.0

    # ── 完成契约构建 ──
    if rt.initial_task_spec is not None:
        kernel.ensure_base_contract(rt.initial_task_spec)

    # ── 人/abort 通道：不属于资源预算，先于内核 ──
    if is_abort_set(rt.abort_event):
        rt.terminated_by = TerminalReason.ABORTED
        state.terminal_error = ErrorEvent(error_code="aborted", message="run aborted")
        return Decision("TERMINATE", TerminalReason.ABORTED)

    # post 只做一次非阻塞对账；no-tool 的有界等待在 governance 分类后进行，
    # 以便预算收尾轮直接跳过等待。all_blocked 不需要 runtime 查询。
    if event.site == "post" and rt.completion_state.jobs:
        from prismclaw.engine.execution.loop.jobs import (
            budget_allows_job_io,
            reconcile_jobs,
        )

        if budget_allows_job_io(rt):
            await reconcile_jobs(rt, wait=False)

    # ── 无工具回合（preflight 独有）：模型停止调用工具 = 完成申报 ──
    prepared_turn = state.prepared_turn
    if event.site == "preflight" and response is not None and not response.tool_calls:
        if prepared_turn is None:
            raise RuntimeError("preflight 阶段缺少 prepared_turn，无法评估完成契约")
        from prismclaw.engine.execution.state.governance import evaluate_no_tool_governance

        _stop_event = replace(
            event,
            is_stop=True,
            declares_blocked=bool(getattr(rt.tool_ctx, "goal_block_intent", None)),
        )
        _gov_t0 = _time.monotonic()
        gov = await evaluate_no_tool_governance(
            rt,
            response=response,
            event=_stop_event,
            kernel=kernel,
            response_policy=rt.response_policy,
            prepared_turn=prepared_turn,
            total_input_tokens=state.ledger.total_input_tokens,
            total_output_tokens=state.ledger.total_output_tokens,
            total_cache_creation_tokens=state.ledger.total_cache_creation_tokens,
            total_cache_read_tokens=state.ledger.total_cache_read_tokens,
        )
        if gov.appended_messages_override:
            state.pending_messages = list(gov.appended_messages_override)
        if gov.done_event is not None:
            state.done_event = gov.done_event
            rt.terminated_by = (
                TerminalReason.MAX_TOKENS if state.max_tokens_hit_in_step else TerminalReason.DONE
            )
        if gov.terminal_code is not None:
            await _terminal.terminate(
                rt,
                state,
                gov.terminal_code,
                message=gov.terminal_message,
                terminated_by=gov.terminated_by,
                review_decision_id=gov.review_decision_id,
            )
        _gov_ms = (_time.monotonic() - _gov_t0) * 1000
        _sc_total_ms = (_time.monotonic() - _sc_t0) * 1000
        if _sc_total_ms > 500.0:
            logger.info(
                "should_continue_timing site=%s iteration=%d total=%.0fms gov=%.0fms kernel=-",
                event.site,
                state.perf.llm_calls,
                _sc_total_ms,
                _gov_ms,
            )
        return gov.decision

    # ── 预算 + 恢复（非完成事件；内核是唯一预算权威）──
    _kernel_t0 = _time.monotonic()
    decision = kernel.decide(event)
    if decision.verdict == "TERMINATE":
        # post 工具回合的终止不经过 no-tool governance；仍需留下本次
        # DeliveryManifest（包括无契约时的 needs_user_input/blocked）。
        from prismclaw.engine.execution.control.completion import ReviewResult
        from prismclaw.engine.execution.state.governance import _persist_review_record

        terminal_review_record = None
        try:
            _, _, terminal_review_record = await _persist_review_record(
                rt,
                task_runtime=rt.task_runtime,
                review=kernel.last_review or ReviewResult(()),
                evidence_ledger=state.ledger.evidence_ledger,
                decision=decision,
            )
        except Exception:
            # 审计留痕失败不能取代内核已经作出的终态裁决；否则预算/阻断
            # 回合会卡在异常路径，连统一清理和 Done/Error 都无法发出。
            # COMPLETE/REPAIR 路径不经过这里，仍向调用方暴露持久化失败。
            import logging

            logging.getLogger(__name__).exception(
                "completion_terminal_review_persist_failed session_id=%s code=%s",
                rt.request.session_id,
                decision.code,
            )
        delivery_review = (
            terminal_review_record if decision.code == TerminalReason.BLOCKED_NO_PROGRESS else None
        )
        await _terminal.terminate(
            rt,
            state,
            decision.code,
            message=delivery_review.reason if delivery_review is not None else None,
            review_decision_id=delivery_review.decision_id if delivery_review else None,
        )
        return decision
    if decision.verdict == "RESTART":
        if event.site == "all_blocked":
            # 盲重启 = 模型原样重发同一批被拒调用。RESTART 必须携带
            # 拒绝原因与「换工具/收敛」指令，否则这一轮重规划没有
            # 任何可用信息（旧实现即此空转）。
            state.pending_messages.append(
                {
                    "role": "user",
                    "content": _build_all_blocked_guidance(
                        state.blocked_tool_results,
                        review_contract=(
                            rt.completion_state.review_contract
                            if rt.completion_state is not None
                            else None
                        ),
                    ),
                }
            )
        return decision
    # 内核 COMPLETE 只在 is_stop=True 时返回（preflight 路径模型停手
    # + contract satisfied / 无 contract）。post 路径 contract satisfied
    # + not is_stop 时内核返回 PROCEED + last_review.accepted=True，
    # after_tool_call 会读内核结果注入收敛提示引导下一轮输出最终答复。

    # ── 工具循环策略（post 独有 — 先 record 再 evaluate）──
    if event.site == "post" and response is not None and response.tool_calls:
        from prismclaw.engine.execution.dispatch.call_handling import (
            evaluate_tool_loop_policies,
            parse_tool_calls,
            record_tool_call_observation,
        )

        _tool_name: str | None = None
        _tool_args: dict[str, Any] = {}
        _first_id = ""
        _parsed = parse_tool_calls(response.tool_calls[:1])
        if _parsed:
            _tool_name = _parsed[0].name or None
            _tool_args = _parsed[0].arguments or {}
            _first_id = _parsed[0].call_id
        _tool_sig = compute_tool_signature(_tool_name or "", _tool_args)

        _first_result = None
        if _first_id:
            for _r in state.last_tool_results or []:
                if getattr(_r, "tool_call_id", "") == _first_id:
                    _first_result = _r
                    break
        elif state.last_tool_results:
            _first_result = state.last_tool_results[0]

        record_tool_call_observation(
            rt.tool_loop_state,
            tool_name=_tool_name,
            tool_signature=_tool_sig,
            result_fingerprint=compute_result_fingerprint(_first_result),
            is_error=bool(_first_result is None or getattr(_first_result, "is_error", False)),
            error_origin=(
                getattr(_first_result, "error_origin", None) if _first_result is not None else None
            ),
        )
        loop_outcome = evaluate_tool_loop_policies(
            state=rt.tool_loop_state,
            config=(
                getattr(rt.deps.config, "run_loop", None) if hasattr(rt.deps, "config") else None
            ),
        )
        from prismclaw.engine.execution.dispatch.call_handling import observe_progress_turn

        progress_guidance = observe_progress_turn(
            rt.tool_loop_state,
            calls=(
                _parsed if len(response.tool_calls) == 1 else parse_tool_calls(response.tool_calls)
            ),
            results=state.last_tool_results,
            original_fingerprints=state.original_result_fingerprints,
        )
        if progress_guidance:
            state.pending_messages.append(
                {"role": "user", "content": progress_guidance},
            )
        rt.state_machine.update_tool_loop_state(rt.tool_loop_state)

        if loop_outcome.action == "warn" and loop_outcome.guidance is not None:
            state.pending_messages.append(
                {"role": "user", "content": loop_outcome.guidance},
            )

        if loop_outcome.action == "freeze":
            if loop_outcome.frozen_signature:
                rt.tool_loop_state.frozen_call_signatures.setdefault(
                    loop_outcome.frozen_signature,
                    0,
                )
            state.pending_messages.append(
                {"role": "user", "content": loop_outcome.guidance},
            )
            rt.state_machine.update_tool_loop_state(rt.tool_loop_state)

    _sc_total_ms = (_time.monotonic() - _sc_t0) * 1000
    if _sc_total_ms > 500.0:
        logger.info(
            "should_continue_timing site=%s iteration=%d total=%.0fms gov=%.0fms kernel=%.0fms",
            event.site,
            state.perf.llm_calls,
            _sc_total_ms,
            _gov_ms if _gov_ms >= 0 else -1.0,
            (_time.monotonic() - _kernel_t0) * 1000,
        )
    return decision
