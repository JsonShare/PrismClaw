"""子代理的 run_loop 骨架适配器。

骨架在固定相位调用 ``should_continue``：
- 轮顶（``stream_llm`` 入口）处理 abort 与墙钟，先于下一次 LLM 调用
- 轮底（post）处理 break_flag 与轮次预算

轮次与墙钟预算统一由 ``BudgetPolicy`` 裁决（与主循环同一实现）。
``LoopState`` 承载消耗量：steps 在 stream 入口自增，因此 post 看到的是
「本轮已计入」的值。触顶在 post 相位 TERMINATE；最后一轮在 system 注入
``final_turn`` 指令，逼模型输出最终结论。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from prismclaw.engine.execution.checkpoint.models import LoopState
from prismclaw.engine.execution.control.budget import (
    BudgetConfig,
    BudgetDecision,
    BudgetPhase,
    BudgetPolicy,
    BudgetState,
    BudgetStopReason,
    DirectiveAudience,
)
from prismclaw.engine.execution.control.budget import (
    render as _render_directives,
)
from prismclaw.engine.execution.control.kernel import (
    Decision,
    LoopEvent,
    budget_terminal_reason,
)
from prismclaw.engine.execution.dispatch.pipeline import LLMStreamError
from prismclaw.engine.execution.loop.agent_loop import run_loop
from prismclaw.engine.execution.loop.types import (
    ExecutePort,
    LoopConfig,
    PreparePort,
    RunLoopState,
    StreamPort,
)
from prismclaw.engine.execution.output.tool_result_rendering import (
    tool_result_to_llm_content,
)
from prismclaw.engine.subagent.core._result_types import SettledSubagentToolSurface
from prismclaw.engine.subagent.core.run_context import SubagentRunInterruptedError
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.content.streaming import ErrorEvent
from prismclaw.schema.llm.errors import LLMError, LLMErrorCode
from prismclaw.schema.llm.request import PackedLLMRequest
from prismclaw.schema.llm.types import LLMResponse

if TYPE_CHECKING:
    from prismclaw.engine.subagent.core._instance_base import _InstanceBase
    from prismclaw.engine.subagent.definition.manifest import AgentManifest

logger = logging.getLogger(__name__)

_OUTCOME_BY_CAUSE = {
    "natural": "success",
    "break_flag": "success",
    "budget_iterations": "budget_exhausted",
    "budget_seconds": "timeout",
    "aborted": "aborted",
    "timeout": "timeout",
    "blocked": "failed",
    "delivery_incomplete": "delivery_incomplete",
    "handoff_rejected": "handoff_rejected",
}
_TERMINAL_STATUS = {
    "success": "completed",
    "aborted": "aborted",
    "budget_exhausted": "truncated",
}


async def run_subagent_turn_loop(
    instance: _InstanceBase,
    *,
    messages: list[dict[str, Any]],
    system_prompt: str,
    model: str,
    budget: BudgetConfig,
    tool_surface: SettledSubagentToolSurface,
    tool_schemas: list[dict[str, Any]],
    sub_ctx: ToolContext,
    parent_ctx: ToolContext,
    manifest: AgentManifest,
) -> tuple[str, int, dict[str, int]]:
    """在共享 run_loop 骨架上驱动子代理：预算统一走 ``BudgetPolicy``。

    返回 (outcome, turns, usage_acc)。触顶 outcome 为 ``budget_exhausted``
    （轮次耗尽）或 ``timeout``（墙钟耗尽）。
    """
    emitter = instance._resolve_progress_emitter(sub_ctx, manifest)
    run_context = getattr(instance, "_run_context", None)
    loop_started_at = time.monotonic()
    # 预算状态：LoopState 只装消耗量，started_at 是策略的时间原点。
    loop_state = LoopState(started_at=loop_started_at)
    policy = BudgetPolicy(budget)
    max_turns = budget.max_steps or 0
    # 绝对墙钟截止：与策略的 origin 同源（started_at + max_seconds）。
    deadline = (loop_started_at + budget.max_seconds) if budget.max_seconds is not None else None
    # 骨架终止原因与末轮计数：cause 由 should_continue / stream_llm 入口写入
    end: dict[str, Any] = {"cause": None, "turns": 0, "llm_turn": None}
    finalization_attempted = False
    delivery_correction_attempted = False

    state = RunLoopState(tool_ctx=sub_ctx)
    # 子代理循环独立维护语义进展；不与父级共享历史工具指纹。
    from prismclaw.engine.state.tool_loop_state import ToolLoopState

    progress_state = ToolLoopState()

    def _budget_decision(phase: BudgetPhase) -> BudgetDecision:
        return policy.evaluate(
            BudgetState.of(loop_state),
            phase=phase,
            now=time.monotonic(),
        )

    async def prepare_next_turn(s: RunLoopState) -> None:
        nonlocal tool_schemas
        settled = instance._settle_tool_surface(sub_ctx=sub_ctx)
        tool_schemas = instance._tools.list_for_llm(settled.visible_tool_names)
        if run_context is not None:
            s.pending_messages.extend(await run_context.collect_pending_messages())

    async def stream_llm(s: RunLoopState) -> AsyncIterator[None]:
        nonlocal finalization_attempted
        # 轮顶终局检查：abort 与墙钟都在 LLM 调用之前
        if sub_ctx.abort.is_set():
            end["cause"], end["turns"] = "aborted", s.iteration
            s.llm_outcome = LLMStreamError(
                error_event=ErrorEvent(
                    error_code="aborted",
                    message="子代理在 LLM 调用前被中止",
                ),
            )
            return
            yield  # pragma: no cover — 使本函数成为 async generator
        if _budget_decision(BudgetPhase.PREPARE).stop_reason is BudgetStopReason.HARD_SECONDS:
            logger.warning(
                "AgentInstance '%s' exhausted time budget before LLM call.",
                manifest.name,
            )
            end["cause"], end["turns"] = "timeout", s.iteration
            s.llm_outcome = LLMStreamError(
                error_event=ErrorEvent(
                    error_code="timeout",
                    message="子代理时间预算在 LLM 调用前已耗尽",
                ),
            )
            return
            yield  # pragma: no cover

        if run_context is not None:
            try:
                await run_context.ensure_active()
            except SubagentRunInterruptedError as exc:
                end["cause"], end["turns"] = "aborted", s.iteration
                s.llm_outcome = LLMStreamError(
                    error_event=ErrorEvent(
                        error_code="interrupted",
                        message=str(exc),
                    ),
                )
                return
                yield  # pragma: no cover

        # 冲刷 run_context 收集的待办消息（用户补充 / 恢复消息）
        if s.pending_messages:
            messages.extend(dict(m) for m in s.pending_messages if isinstance(m, dict))
            s.pending_messages = []

        await asyncio.sleep(0)
        logger.info(
            "llm_request_start session_id=%s subagent=%s turn=%d model=%s tool_count=%d",
            sub_ctx.session_id,
            manifest.name,
            s.iteration + 1,
            model,
            len(tool_schemas),
        )
        _t0 = time.monotonic()
        end["llm_turn"] = None  # 本轮 LLM 未完成；异常终态 turn 以此区分阶段
        turn_no = s.iteration + 1
        # 消耗自增与指令注入同一处：STREAM 相位看到的是本轮已计入的值。
        loop_state.steps_spent += 1
        _decision = _budget_decision(BudgetPhase.STREAM)
        # 运行时 system 指令：只追加到 system，不动 messages。子代理面向父
        # Agent（CALLER），无用户侧上下文预算。
        request_system = system_prompt
        for _d in _render_directives(_decision, audience=DirectiveAudience.CALLER):
            request_system = f"{request_system}\n\n{_d.text}"
        # 与主循环一致：last_turn 不再提供工具，避免模型在收尾轮继续派活；
        # 工具调用即使已生成，也会在 execute_tools 的硬截止检查处被拦截。
        request_tools = [] if _decision.freeze_tools else tool_schemas
        remaining_hard = deadline - time.monotonic() if deadline is not None else None
        call_cap = _decision.per_call_cap_s or 0.0
        wait_s = remaining_hard
        if call_cap > 0:
            wait_s = min(wait_s, call_cap) if wait_s is not None else call_cap
        logger.info(
            "llm_request_budget session_id=%s subagent=%s turn=%d "
            "remaining_hard_s=%s call_cap_s=%s freeze_tools=%s",
            sub_ctx.session_id,
            manifest.name,
            turn_no,
            None if remaining_hard is None else round(remaining_hard, 3),
            round(call_cap, 3),
            _decision.freeze_tools,
        )
        request_timeout_s = max(wait_s, 0.001) if wait_s is not None else None
        try:
            response = await asyncio.wait_for(
                instance._llm.complete(
                    request=PackedLLMRequest(
                        messages=messages,
                        system=request_system,
                        context_payload=None,
                        cache_strategy={},
                        timeout_s=request_timeout_s,
                    ),
                    model=model,
                    tools=request_tools,
                    abort_event=sub_ctx.abort,
                ),
                timeout=request_timeout_s,
            )
        except (TimeoutError, LLMError) as exc:
            if isinstance(exc, LLMError) and exc.code != LLMErrorCode.TIMEOUT:
                raise
            logger.info(
                "llm_request_end session_id=%s subagent=%s turn=%d status=timeout duration_ms=%d",
                sub_ctx.session_id,
                manifest.name,
                s.iteration + 1,
                int((time.monotonic() - _t0) * 1000),
            )
            remaining = deadline - time.monotonic() if deadline is not None else None
            if (
                not finalization_attempted
                and remaining is not None
                and remaining >= 1.0
            ):
                finalization_attempted = True
                logger.warning(
                    "AgentInstance '%s' LLM call hit its cap; attempting one short finalization.",
                    manifest.name,
                )
                final_system = (
                    f"{system_prompt}\n\n<system_directive scope=\"finalization\">\n"
                    "上一次生成已超时。现在只输出一个简短 JSON envelope：summary、status、"
                    "stage、execution、open_questions、artifact_refs 和已有 handoff 关键字段。"
                    "不要调用工具，不要复制长表格或完整矩阵；完整内容只引用已写入的 outbox。"
                    "</system_directive>"
                )
                try:
                    response = await asyncio.wait_for(
                        instance._llm.complete(
                            request=PackedLLMRequest(
                                messages=messages,
                                system=final_system,
                                context_payload=None,
                                cache_strategy={},
                                timeout_s=remaining,
                                max_output_tokens=1600,
                            ),
                            model=model,
                            tools=[],
                            abort_event=sub_ctx.abort,
                        ),
                        timeout=remaining,
                    )
                except (TimeoutError, LLMError) as exc:
                    if isinstance(exc, LLMError) and exc.code != LLMErrorCode.TIMEOUT:
                        raise
                    response = None
                assistant_text = (
                    (getattr(response, "text", "") or "") if response is not None else ""
                )
                finish_reason = getattr(response, "finish_reason", None)
                if finish_reason == "length":
                    logger.warning(
                        "AgentInstance '%s' short finalization was truncated at output cap.",
                        manifest.name,
                    )
                if assistant_text.strip() and finish_reason != "length":
                    messages.append({"role": "assistant", "content": assistant_text})
                    usage = getattr(response, "usage", None)
                    if usage is not None:
                        s.ledger.total_input_tokens += int(
                            getattr(usage, "input_tokens", 0) or 0
                        )
                        s.ledger.total_output_tokens += int(
                            getattr(usage, "output_tokens", 0) or 0
                        )
                    # 交给 preflight 的无工具响应路径正常结束；不能在这里
                    # 直接 return，否则 run_loop 会把 response=None 带入下一轮。
                    s.llm_response = response
                    end["llm_turn"] = s.iteration + 1
                    return
            logger.warning(
                "AgentInstance '%s' timed out waiting for LLM response.",
                manifest.name,
            )
            end["cause"], end["turns"] = "timeout", s.iteration
            s.llm_outcome = LLMStreamError(
                error_event=ErrorEvent(
                    error_code="timeout",
                    message="LLM 调用超出子代理时间预算",
                ),
            )
            return
            yield  # pragma: no cover

        logger.info(
            "llm_request_end session_id=%s subagent=%s turn=%d status=ok duration_ms=%d",
            sub_ctx.session_id,
            manifest.name,
            s.iteration + 1,
            int((time.monotonic() - _t0) * 1000),
        )
        end["llm_turn"] = s.iteration + 1

        usage = getattr(response, "usage", None)
        if usage is not None:
            s.ledger.total_input_tokens += int(getattr(usage, "input_tokens", 0) or 0)
            s.ledger.total_output_tokens += int(getattr(usage, "output_tokens", 0) or 0)

        assistant_text = getattr(response, "text", "") or ""
        tool_calls = list(getattr(response, "tool_calls", None) or [])
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": assistant_text}
        if tool_calls:
            assistant_msg["tool_calls"] = tool_calls
        if run_context is not None:
            await run_context.persist_assistant(assistant_text, tool_calls)
        messages.append(assistant_msg)

        instance._emit_progress(
            emitter,
            sub_ctx=sub_ctx,
            manifest=manifest,
            turn=turn_no,
            max_turns=max_turns,
            partial_status="tool_calling" if tool_calls else "thinking",
            current_tool=None,
            started_at=loop_started_at,
        )
        s.llm_response = response
        return
        yield  # pragma: no cover

    async def execute_tools(
        s: RunLoopState, response: LLMResponse, allowed_calls: list[dict[str, Any]]
    ) -> AsyncIterator[None]:
        # 子代理无 before_tool_call 门控（恒 None），allowed_calls 即全量解析结果；
        # 分发走原始 tool_calls（与旧 _loop 同一入参形态），坏调用由
        # execute_preflighted_tool_calls 自行转错误结果。
        tool_calls = list(getattr(response, "tool_calls", None) or [])
        turn_no = s.iteration + 1
        instance._emit_progress(
            emitter,
            sub_ctx=sub_ctx,
            manifest=manifest,
            turn=turn_no,
            max_turns=max_turns,
            partial_status="tool_running",
            current_tool=instance._first_tool_name(tool_calls),
            current_tool_summary=instance._summarize_tool_call(tool_calls),
            started_at=loop_started_at,
        )
        # dispatch 前墙钟门：超时不再执行工具，本轮 assistant tool_calls
        # 保持未配对状态
        if _budget_decision(BudgetPhase.STREAM).stop_reason is BudgetStopReason.HARD_SECONDS:
            logger.warning(
                "AgentInstance '%s' exhausted time budget before tool dispatch.",
                manifest.name,
            )
            end["cause"], end["turns"] = "timeout", turn_no
            return
            yield  # pragma: no cover
        if run_context is not None:
            try:
                await run_context.before_tool_dispatch(tool_calls, instance._tools)
            except SubagentRunInterruptedError as exc:
                end["cause"], end["turns"] = "aborted", turn_no
                s.llm_outcome = LLMStreamError(
                    error_event=ErrorEvent(
                        error_code="interrupted",
                        message=str(exc),
                    ),
                )
                return
                yield  # pragma: no cover
        tool_results = await instance._dispatch_tool_calls(
            tool_calls,
            sub_ctx=sub_ctx,
            parent_ctx=parent_ctx,
            manifest=manifest,
        )
        instance._emit_progress(
            emitter,
            sub_ctx=sub_ctx,
            manifest=manifest,
            turn=turn_no,
            max_turns=max_turns,
            partial_status="tool_calling",
            current_tool=None,
            started_at=loop_started_at,
        )
        if run_context is not None:
            await run_context.persist_tool_results(tool_calls, tool_results)
        for call, result in zip(tool_calls, tool_results, strict=False):
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.get("id", "") or result.tool_call_id,
                    "content": tool_result_to_llm_content(result),
                }
            )
        raw_turn_state = sub_ctx.turn_state
        if raw_turn_state is not None:
            from prismclaw.engine.state.turn_state import TurnState

            turn_state = (
                raw_turn_state
                if isinstance(raw_turn_state, TurnState)
                else TurnState.model_validate(raw_turn_state)
            )
            from prismclaw.engine.state.turn_state import record_tool_discoveries

            record_tool_discoveries(turn_state, tool_results)
            sub_ctx.turn_state = turn_state
        s.last_tool_results = list(tool_results)
        from prismclaw.engine.execution.dispatch.call_handling import (
            observe_progress_turn,
            parse_tool_calls,
        )

        parsed_calls = parse_tool_calls(tool_calls)
        from prismclaw.engine.execution.loop._loop_helpers import (
            compute_result_fingerprint,
        )

        original_fingerprints = {
            str(getattr(result, "tool_call_id", "") or ""): compute_result_fingerprint(result)
            for result in tool_results
        }
        progress_guidance = observe_progress_turn(
            progress_state,
            calls=parsed_calls,
            results=tool_results,
            original_fingerprints=original_fingerprints,
        )
        if progress_guidance:
            messages.append({"role": "user", "content": progress_guidance})
        from prismclaw.engine.execution.control.evidence import (
            source_evidence_for_tool_result,
        )

        calls_by_id = {call.call_id: call for call in parsed_calls}
        for result in tool_results:
            call = calls_by_id.get(getattr(result, "tool_call_id", ""))
            if call is None:
                continue
            evidence_items = source_evidence_for_tool_result(
                call,
                result,
                child_run_id=sub_ctx.subagent_run_id,
                child_session_id=sub_ctx.session_id,
            )
            sub_ctx.source_evidence.extend(
                item.model_dump(mode="json") for item in evidence_items
            )
        # A run may execute many retrieval calls; retain a bounded projection
        # while preserving first-seen order for audit.
        if len(sub_ctx.source_evidence) > 100:
            sub_ctx.source_evidence = sub_ctx.source_evidence[-100:]
        return
        yield  # pragma: no cover

    async def should_continue(
        s: RunLoopState,
        response: LLMResponse,
        *,
        event: LoopEvent,
    ) -> Decision:
        nonlocal delivery_correction_attempted
        if end["cause"] is not None:
            # 终局已定（如 dispatch 前墙钟超时），post 相位不得覆盖
            return Decision("TERMINATE", "subagent_terminal_pre_set")
        if event.site == "preflight":
            tool_calls = list(getattr(response, "tool_calls", None) or [])
            if not tool_calls:
                submission = sub_ctx.handoff_submission_state or {}
                if submission.get("terminal") == "rejected":
                    end["cause"], end["turns"] = "handoff_rejected", s.iteration + 1
                    return Decision("TERMINATE", "subagent_handoff_rejected")
                if sub_ctx.handoff_submission_required and not submission.get("accepted"):
                    budget_decision = _budget_decision(BudgetPhase.DECIDE)
                    can_correct = (
                        not delivery_correction_attempted
                        and not budget_decision.should_stop
                        and not budget_decision.last_turn
                    )
                    if can_correct:
                        delivery_correction_attempted = True
                        called_tools = {
                            str(call.get("name") or "")
                            for message in messages
                            if isinstance(message, dict)
                            for call in (message.get("tool_calls") or [])
                            if isinstance(call, dict)
                        }
                        evidence_note = (
                            "本执行记录中没有任何工具调用；"
                            "不得声称已读取文件、检索或写入 artifact。"
                            if not called_tools
                            else (
                                "本执行已调用工具："
                                f"{', '.join(sorted(called_tools))}；"
                                "但没有有效 handoff 提交。"
                            )
                        )
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "<system_directive scope=\"delivery_correction\">\n"
                                    f"{evidence_note}\n"
                                    "现在只做必要的最小补证：先实际读取任务指定材料；"
                                    "如需声称写入文件，必须先成功调用写入工具。"
                                    "然后调用 submit_handoff，不要在最终文本重复 JSON。"
                                    "无法完成的事项如实写入 missing/partial_reason，"
                                    "不得编造已执行。"
                                    "</system_directive>"
                                ),
                            }
                        )
                        return Decision("RESTART", "subagent_handoff_delivery_correction")
                    end["cause"], end["turns"] = "delivery_incomplete", s.iteration + 1
                    return Decision("TERMINATE", "subagent_handoff_not_submitted")
                # 自然完成（thinking 已在 stream_llm 发出）
                end["cause"], end["turns"] = "natural", s.iteration + 1
                return Decision("COMPLETE", "subagent_natural")
            return Decision("PROCEED", "ok")
        if event.site == "all_blocked":
            # 子代理无全拒治理路径（before_tool_call 恒 None）；防御性终止
            end["cause"], end["turns"] = "blocked", s.iteration
            return Decision("TERMINATE", "subagent_blocked")
        # site == "post"
        submission = sub_ctx.handoff_submission_state or {}
        if submission.get("terminal") == "rejected":
            end["cause"], end["turns"] = "handoff_rejected", s.iteration + 1
            return Decision("TERMINATE", "subagent_handoff_rejected")
        if sub_ctx.should_break_after_results:
            # 开启提交协议的成员只有 accepted submission 才能以 break_flag
            # 提前完成；其他工具或未开启成员保持原有语义。
            delivery_ok = (
                submission.get("accepted")
                or not sub_ctx.handoff_submission_required
            )
            end["cause"], end["turns"] = (
                ("break_flag" if delivery_ok else "handoff_rejected"),
                s.iteration + 1,
            )
            return Decision("COMPLETE", "subagent_break_flag")
        # 轮次/墙钟预算统一由 BudgetPolicy 裁决（DECIDE 相位 = 轮底）。
        _decision = _budget_decision(BudgetPhase.DECIDE)
        # should_stop 的定义就是 stop_reason is not None，但那是 property 里的
        # 不变量，mypy 不会替我们携带；这里显式带上判断，两种实现都不失真。
        if _decision.should_stop and _decision.stop_reason is not None:
            _reason = budget_terminal_reason(_decision.stop_reason)
            end["cause"], end["turns"] = _reason.value, s.iteration + 1
            return Decision("TERMINATE", f"subagent_{_reason.value}")
        return Decision("PROCEED", "ok")

    config = LoopConfig(
        prepare=PreparePort(prepare_next_turn=prepare_next_turn),
        stream=StreamPort(stream_llm=stream_llm),
        execute=ExecutePort(execute_tools=execute_tools),
        should_continue=should_continue,
    )

    try:
        async for _event in run_loop(state, config):
            pass  # 子代理无事件流消费者；骨架内部事件一律忽略
    except asyncio.CancelledError:
        instance._emit_terminal(
            emitter,
            sub_ctx=sub_ctx,
            manifest=manifest,
            turn=end["llm_turn"] if end["llm_turn"] is not None else state.iteration,
            max_turns=max_turns,
            partial_status="aborted",
            started_at=loop_started_at,
        )
        raise
    except Exception:
        instance._emit_terminal(
            emitter,
            sub_ctx=sub_ctx,
            manifest=manifest,
            turn=end["llm_turn"] if end["llm_turn"] is not None else state.iteration,
            max_turns=max_turns,
            partial_status="failed",
            started_at=loop_started_at,
        )
        raise

    if end["cause"] is None:
        # 防御：骨架终止必经上述路径之一
        outcome, turns = "failed", state.iteration
    else:
        outcome = _OUTCOME_BY_CAUSE[end["cause"]]
        turns = end["turns"]

    usage_acc = {
        "input_tokens": state.ledger.total_input_tokens,
        "output_tokens": state.ledger.total_output_tokens,
    }

    instance._emit_terminal(
        emitter,
        sub_ctx=sub_ctx,
        manifest=manifest,
        turn=turns,
        max_turns=max_turns,
        partial_status=_TERMINAL_STATUS.get(outcome, "failed"),
        started_at=loop_started_at,
    )
    return outcome, turns, usage_acc
