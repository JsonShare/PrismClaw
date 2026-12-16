"""terminal — 终态收敛 + 持久化 + HITL + steering。

由 ``build_loop_config`` 绑定到 ExecutePort 的插槽：
- ``terminate``：幂等终态副作用（清计数、mark_blocked、快照、设 terminal_error）
- ``persist_turn``：合并 denied / clarified 两种落树
- ``check_hitl`` / ``wait_for_clarification``：HITL 检测与等待
- ``get_steering_messages``：steering 消费与落树

所有函数以 ``rt: LoopRuntime`` 为第一参数，显式读写受控字段。
"""

from __future__ import annotations

import logging
import time as _time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from prismclaw.engine.execution.dispatch.call_handling import ParsedToolCall
    from prismclaw.schema.content.streaming import ToolCallEnd
    from prismclaw.schema.llm.types import LLMResponse

from prismclaw.engine.execution.checkpoint import persist_run_snapshot
from prismclaw.engine.execution.control.kernel import TerminalReason
from prismclaw.engine.execution.loop._loop_helpers import (
    _build_clarify_request,
    _close_orphaned_tool_calls,
    _persist_blocked_tool_results,
    _persist_clarified_turn,
)
from prismclaw.engine.execution.loop.runtime import LoopRuntime
from prismclaw.engine.execution.loop.types import (
    HITLCheckResult,
    RunLoopState,
)
from prismclaw.engine.execution.state.task_persistence import (
    _evaluate_and_apply_task_mutation,
    _new_task_mutation,
)
from prismclaw.schema.agent.task_runtime import ReviewDecisionRecord
from prismclaw.schema.content.streaming import ErrorEvent

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 终态副作用 — terminate 与 teardown 共用的原子操作
# ---------------------------------------------------------------------------


async def persist_snapshot_fn(rt: LoopRuntime) -> None:
    """持久化当前运行快照。"""
    if rt.completion_state is not None:
        from prismclaw.engine.execution.checkpoint.persistence import CompletionSnapshot

        rt.snapshot.completion = CompletionSnapshot.from_state(rt.completion_state)
    store = rt.deps.session_store
    if store is None:
        # 快照是会话树的 CustomEntry，必须经 store 提交。缺 store 时在此
        # 明确失败：静默跳过会让 checkpoint 永久缺失，恢复时表现为「这次
        # run 从未存在」，比直接报错更难查。
        raise RuntimeError("session_store 未配置，无法持久化运行快照")
    await persist_run_snapshot(
        store,
        rt.tree,
        rt.snapshot,
        snapshot_store=rt.deps.persistence.run_snapshot_store,
    )


async def mark_task_blocked(rt: LoopRuntime, reason: str) -> None:
    """标记任务为 blocked 状态。"""
    if rt.task_runtime is None:
        return
    if rt.task_runtime.state == "blocked":
        return
    mutation = _new_task_mutation(
        rt.task_runtime,
        actor_kind="system",
        mutation_type="task.block",
        patch={"reason": reason},
    )
    rt.task_runtime, _accepted, _reason = await _evaluate_and_apply_task_mutation(
        deps=rt.deps,
        tree=rt.tree,
        snapshot=rt.snapshot,
        task_runtime=rt.task_runtime,
        mutation=mutation,
        evidence_records=rt.evidence_ledger,
    )


def record_review_outcome(rt: LoopRuntime, record: ReviewDecisionRecord) -> None:
    """审查遥测（只度量，不计数）。"""
    rt.hotpath.observe(
        "turn.review.repair",
        1.0 if record.verdict == "repair" else 0.0,
        labels={"action": record.verdict},
    )


# ---------------------------------------------------------------------------
# terminate — 终态副作用的唯一实现
# ---------------------------------------------------------------------------


async def terminate(
    rt: LoopRuntime,
    state: RunLoopState,
    code: str,
    *,
    message: str | None = None,
    terminated_by: TerminalReason | None = None,
    review_decision_id: str | None = None,
) -> None:
    """终态副作用的唯一实现：清计数、标记阻塞、持久化快照、产出错误事件。

    幂等：``state.terminal_error`` 已设置时直接返回，不重复副作用。

    ``code`` 是 ErrorEvent 的错误码；``terminated_by`` 是遥测用的终态标签，
    缺省与 ``code`` 相同。
    """
    if state.terminal_error is not None:
        return

    import asyncio

    lock = getattr(rt, "terminal_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        rt.terminal_lock = lock
    async with lock:
        if state.terminal_error is not None:
            return
        await _terminate_once(
            rt,
            state,
            code,
            message=message,
            terminated_by=terminated_by,
            review_decision_id=review_decision_id,
        )


async def _terminate_once(
    rt: LoopRuntime,
    state: RunLoopState,
    code: str,
    *,
    message: str | None,
    terminated_by: TerminalReason | None,
    review_decision_id: str | None,
) -> None:
    """在 terminal_lock 内执行唯一一次终态副作用。"""
    if rt.tool_loop_state is not None:
        # run 终止时必须把所有 run 级状态清干净——下次 run 从 checkpoint
        # 恢复时 tool_loop_state 可能残留（resume 场景），跨 run 污染不可接受。
        rt.tool_loop_state.compaction_failures = 0
        rt.tool_loop_state.recent_tool_signatures.clear()
        rt.tool_loop_state.consecutive_external_errors = 0
        rt.tool_loop_state.consecutive_external_same_signature = 0
        rt.tool_loop_state.last_external_signature = ""
        rt.tool_loop_state.frozen_tools.clear()
        rt.tool_loop_state.frozen_call_signatures.clear()
        rt.tool_loop_state.tool_attempt_events.clear()
        rt.tool_loop_state.frozen_call_defied = False
        rt.state_machine.update_tool_loop_state(rt.tool_loop_state)

    # kernel 级一次性护栏：run 终止时重置，防止 checkpoint 恢复时跨 run 污染。
    if rt.completion_kernel is not None:
        rt.completion_kernel.finalize_injected = False

    # 闭集收敛：terminated_by 显式给出时优先；否则 code 必须本身就是
    # 合法的 TerminalReason（内核/治理的终态码），否则在此刻抛错，
    # 杜绝新的魔法字符串渗入遥测通道。
    rt.terminated_by = terminated_by or TerminalReason(code)
    if code != "aborted":
        await mark_task_blocked(rt, code)
    await persist_snapshot_fn(rt)

    state.terminal_error = ErrorEvent(
        error_code=code,
        message=message or rt.terminal_messages.get(code, "任务终止"),
        review_decision_id=review_decision_id,
    )


# ---------------------------------------------------------------------------
# persist_turn — 合并 denied / clarified 两种落树
# ---------------------------------------------------------------------------


async def persist_turn(
    rt: LoopRuntime,
    response: LLMResponse,
    kind: str,
    *,
    blocked_events: list[ToolCallEnd] | None = None,
    allowed_calls: list[ParsedToolCall] | None = None,
    ask_call_id: str | None = None,
    answer: str | None = None,
) -> None:
    """落树回合（denied 或 clarified）。

    ``kind="denied"``：全拒回合（assistant + 被拒结果）。
    ``kind="clarified"``：HITL 回合（assistant + ask 结果 + 跳过结果 + answer），
    需传 ``allowed_calls`` / ``ask_call_id`` / ``answer``。

    失败不中断骨架（尽力而为），但必须闭合配对：assistant 已落树而结果写入
    失败时，用 ``_close_orphaned_tool_calls`` 闭合孤立 tool_calls。
    """
    from prismclaw.engine.execution.dispatch.response_handling import (
        append_assistant_response,
    )
    from prismclaw.engine.execution.dispatch.turn_utils import strip_noise
    from prismclaw.engine.execution.loop.tree_writer import _append

    try:
        await append_assistant_response(
            deps=rt.deps,
            tree=rt.tree,
            append_entry=_append,
            text=strip_noise(response.text or ""),
            tool_calls=response.tool_calls,
        )

        if kind == "denied":
            if blocked_events:
                await _persist_blocked_tool_results(
                    deps=rt.deps,
                    tree=rt.tree,
                    blocked_events=blocked_events,
                )
        elif kind == "clarified":
            await _persist_clarified_turn(
                deps=rt.deps,
                tree=rt.tree,
                response=response,
                allowed_calls=allowed_calls or [],
                ask_call_id=ask_call_id or "",
                answer=answer,
            )
        else:
            raise ValueError(f"persist_turn: unknown kind={kind!r}")
    except Exception:
        logger.warning("persist_turn(%s) failed", kind, exc_info=True)
        await _close_orphaned_tool_calls(
            deps=rt.deps,
            tree=rt.tree,
            tool_calls=response.tool_calls or [],
        )


# ---------------------------------------------------------------------------
# HITL — check + wait（共享 _hitl_impl，保留两个端口薄 wrapper）
# ---------------------------------------------------------------------------


def check_hitl(
    rt: LoopRuntime,
    calls: list[ParsedToolCall],
) -> HITLCheckResult | None:
    """HITL 检测。AskUserQuestion 需要跨 yield 边界处理。

    契约：AskUserQuestion 若对模型可见（可被调用），则运行时依赖
    ``deps.session_queue`` 必须存在。二者不一致属配置错误，必须在此
    fail fast，不允许静默降级为「当普通工具执行」。
    """
    from prismclaw.engine.toolkit.builtin.tool_helpers import _is_ask_user_question

    ask_user_calls = [c for c in calls if _is_ask_user_question(c)]
    if not ask_user_calls:
        return None
    if not hasattr(rt.deps, "session_queue") or rt.deps.session_queue is None:
        raise RuntimeError(
            "AskUserQuestion 被调用，但 deps.session_queue 为 None："
            "该交互式工具在没有澄清通道时仍对模型可见。"
            "只要 session_queue 不可用，就必须隐藏 AskUserQuestion"
            "（HeadlessModeReducer）。"
        )
    ask_call = ask_user_calls[0]
    from prismclaw.engine.execution.dispatch.tool_authorization import (
        denied_execution_reason,
    )

    denied_reason = denied_execution_reason(
        rt.deps.tools, "ask_user_question", rt.tool_ctx
    )
    if rt.tool_ctx is not None and denied_reason is not None:
        return HITLCheckResult(needs_clarification=False)
    return HITLCheckResult(
        needs_clarification=True,
        clarification_request=_build_clarify_request(ask_call, rt.tool_ctx, rt.deps, rt.request),
    )


async def wait_for_clarification(
    rt: LoopRuntime,
    hitl: HITLCheckResult,
) -> str | None:
    """等待用户回答（纯等待不落树）。

    **无限等待**：执行在此暂停，只有用户提交作答才恢复。返回 None 表示
    非用户作答（abort / stale / 会话结束），骨架据此终止本轮。

    **不落树 answer**：落树由 ``persist_turn(kind="clarified")`` 统一负责
    （assistant(tool_calls) → tool 结果；答案只存在于 ask 工具结果中）。

    **等待时间不计入运行预算**：用户在想问题 / 打字回答的时间不是引擎
    消耗的算力。返回时扣除等待时间——把唯一 run 时钟
    ``loop_state.started_at``（及镜像 ``run_started``）往后推同样的值，
    让后续所有 deadline 检查（stream_llm、pipeline、BudgetPolicy、内核预算）
    自动读到正确的剩余时间。
    """
    # ``check_hitl`` 已保证：AskUserQuestion 对模型可见 ⇒ session_queue 必存在
    # （否则在那里就 fail fast）。入口处收窄一次，把这条不变量固化成本函数的
    # 前置条件，避免三处各自判断 None。
    queue = rt.deps.session_queue
    if queue is None:
        raise RuntimeError(
            "wait_for_clarification 需要 deps.session_queue："
            "该路径必须经由 check_hitl 进入（它已保证澄清通道存在）。"
        )
    queue.set_phase("awaiting_clarification")
    _clarify_request = hitl.clarification_request
    if _clarify_request is None:
        queue.set_phase(None)
        raise RuntimeError(
            "HITLCheckResult.needs_clarification=True 但缺少 clarification_request："
            "无法确定等待哪一次澄清，拒绝以空 approval_id 无限等待。"
        )
    _wait_id = _clarify_request.approval_id
    logger.warning(
        "hitl.wait.start approval_id=%s (无限等待，仅用户作答恢复)",
        _wait_id,
    )
    _wait_t0 = _time.monotonic()
    try:
        answer: str | None = await queue.wait_for_clarification(_wait_id)
    finally:
        queue.set_phase(None)
    _elapsed = _time.monotonic() - _wait_t0

    # ── 把等待时间从运行预算中扣除 ──
    _deduct_wait_time_from_budget(rt, _elapsed)

    logger.warning(
        "hitl.wait.done approval_id=%s elapsed=%.1fs answered=%s "
        "run_started_deduced=%.1fs started_at=%.1f",
        _wait_id,
        _elapsed,
        answer is not None,
        _elapsed,
        _read_attr(rt, "run_state", "loop_state", "started_at") or 0.0,
    )
    return answer


def _deduct_wait_time_from_budget(rt: LoopRuntime, elapsed_s: float) -> None:
    """把澄清等待时间从运行预算中扣除（推 run 时钟起点）。

    唯一真相源是 ``loop_state.started_at``（软/硬截止时点均由其派生）；
    ``rt.run_started`` 是下游每轮读取的同值镜像，必须同步平移，
    否则 stream 的剩余时间与策略判定会分叉。

    防御：字段未初始化（0 或 None）时跳过，不改变原值。
    """
    if elapsed_s <= 0.0:
        return

    _loop_state = getattr(getattr(rt, "run_state", None), "loop_state", None)
    if _loop_state is not None and getattr(_loop_state, "started_at", 0.0) > 0.0:
        _loop_state.started_at += elapsed_s
        rt.run_started = _loop_state.started_at
        tool_ctx = getattr(rt, "tool_ctx", None)
        policy = getattr(rt, "budget_policy", None)
        max_seconds = getattr(getattr(policy, "config", None), "max_seconds", None)
        if tool_ctx is not None:
            tool_ctx.run_deadline_at = (
                _loop_state.started_at + max_seconds
                if isinstance(max_seconds, (int, float)) and max_seconds > 0
                else None
            )


def _read_attr(obj: object, *path: str) -> object:
    """链式 getattr，中间任一环节 None 时返回 None。"""
    cur = obj
    for p in path:
        if cur is None:
            return None
        cur = getattr(cur, p, None)
    return cur


# ---------------------------------------------------------------------------
# steering — 消费 + 落树
# ---------------------------------------------------------------------------


async def get_steering_messages(
    rt: LoopRuntime,
) -> list[str]:
    """steering 消费：drain 会话队列 + 落树原样 user 消息。

    返回注入文本列表（空列表 = 无 steering）。落树走 HITL 同款路径，
    prepare_next_turn 树重建时带入 LLM 上下文；不进 pending_messages。
    run 结束时未消费的 steering 由 chat_runner 的 settle_steering_after_run
    兜底转回排队。非 web channel 恒返回空。

    用户方向调整 = 新进展信号：清 frozen_call_defied 一次性嫌疑。
    """
    cid = rt.request.conversation_id
    if cid is None or rt.deps.session_queue is None:
        return []
    items = rt.deps.session_queue.drain_steering(cid)
    if not items:
        return []

    from prismclaw.engine.execution.loop.tree_writer import _append
    from prismclaw.schema.agent.session import MessageEntry
    from prismclaw.schema.session.types import generate_entry_id, now_iso

    texts: list[str] = []
    for msg, _handler in items:
        content = msg.content
        if not content:
            continue
        await _append(
            rt.deps,
            rt.tree,
            MessageEntry(
                id=generate_entry_id(set(rt.tree.entries.keys())),
                parent_id=rt.tree.leaf_id,
                timestamp=now_iso(),
                role="user",
                content=content,
            ),
        )
        texts.append(content)

    if texts and rt.tool_loop_state is not None and rt.tool_loop_state.frozen_call_defied:
        rt.tool_loop_state.frozen_call_defied = False
        rt.state_machine.update_tool_loop_state(rt.tool_loop_state)
    return texts
