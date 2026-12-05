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

    state = RunLoopState(tool_ctx=sub_ctx)

    def _budget_decision(phase: BudgetPhase) -> BudgetDecision:
        return policy.evaluate(
            BudgetState.of(loop_state),
            phase=phase,
            now=time.monotonic(),
        )

    async def prepare_next_turn(s: RunLoopState) -> None:
        if run_context is None:
            return
        s.pending_messages.extend(await run_context.collect_pending_messages())

    async def stream_llm(s: RunLoopState) -> AsyncIterator[None]:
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
        try:
            response = await asyncio.wait_for(
                instance._llm.complete(
                    request=PackedLLMRequest(
                        messages=messages,
                        system=request_system,
                        context_payload=None,
                        cache_strategy={},
                    ),
                    model=model,
                    tools=tool_schemas,
                    abort_event=sub_ctx.abort,
                ),
                timeout=(max(deadline - time.monotonic(), 0.001) if deadline is not None else None),
            )
        except TimeoutError:
            logger.info(
                "llm_request_end session_id=%s subagent=%s turn=%d status=timeout duration_ms=%d",
                sub_ctx.session_id,
                manifest.name,
                s.iteration + 1,
                int((time.monotonic() - _t0) * 1000),
            )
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
        s.last_tool_results = list(tool_results)
        return
        yield  # pragma: no cover

    async def should_continue(
        s: RunLoopState,
        response: LLMResponse,
        *,
        event: LoopEvent,
    ) -> Decision:
        if end["cause"] is not None:
            # 终局已定（如 dispatch 前墙钟超时），post 相位不得覆盖
            return Decision("TERMINATE", "subagent_terminal_pre_set")
        if event.site == "preflight":
            tool_calls = list(getattr(response, "tool_calls", None) or [])
            if not tool_calls:
                # 自然完成（thinking 已在 stream_llm 发出）
                end["cause"], end["turns"] = "natural", s.iteration + 1
                return Decision("COMPLETE", "subagent_natural")
            return Decision("PROCEED", "ok")
        if event.site == "all_blocked":
            # 子代理无全拒治理路径（before_tool_call 恒 None）；防御性终止
            end["cause"], end["turns"] = "blocked", s.iteration
            return Decision("TERMINATE", "subagent_blocked")
        # site == "post"
        if sub_ctx.should_break_after_results:
            end["cause"], end["turns"] = "break_flag", s.iteration + 1
            return Decision("COMPLETE", "subagent_break_flag")
        # 轮次/墙钟预算统一由 BudgetPolicy 裁决（DECIDE 相位 = 轮底）。
        _decision = _budget_decision(BudgetPhase.DECIDE)
        if _decision.should_stop:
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
