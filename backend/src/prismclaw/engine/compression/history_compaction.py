from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final, Protocol

if TYPE_CHECKING:
    from prismclaw.engine.compression.ports import ContextRuntimePorts
    from prismclaw.engine.execution.checkpoint import CompressionRuntimeState

    # 类型注解所需，runtime 通过 deps.ports 访问。
    from prismclaw.engine.execution.query.state import QueryLoopState
    from prismclaw.engine.task_profile.service import TaskCompactionPolicy
    from prismclaw.schema.agent.types import RunRequest
    from prismclaw.schema.config.config import AgentRunConfig
    from prismclaw.schema.session import SessionTree
    from prismclaw.schema.session.event_logger import SessionEntry
    from prismclaw.schema.storage.storage_types import SessionStore

from prismclaw.engine.compression._autocompact_breaker import (
    _METRIC_AUTOCOMPACT_FAILURE,
    _METRIC_AUTOCOMPACT_GAUGE,
    _METRIC_AUTOCOMPACT_OPEN,
    _METRIC_AUTOCOMPACT_SUCCESS,
    _METRIC_AUTOCOMPACT_TRIGGER,
    _emit_breaker_metric,
    _persist_breaker_state,
    _persist_summary_text,
    _resolve_breaker,
)
from prismclaw.engine.compression._compact_prompt import (
    CompactionPromptInputs,
    build_continuation_phrase,
)
from prismclaw.engine.compression._ptl_retry import (
    _compact_with_ptl_retry,
    truncate_head_for_ptl_retry,
)
from prismclaw.engine.compression._soft_budget import (
    SoftBudgetExhaustedError,
    evaluate_soft_budget,
    maybe_raise_soft_budget_exhausted,
)
from prismclaw.engine.compression.budget_orchestrator import HistoryCompactionAssessment
from prismclaw.engine.compression.compaction import (
    estimate_messages_tokens,
)
from prismclaw.engine.compression.hardening import carry_forward_missing_sections
from prismclaw.engine.compression.state_store import (
    COMPACTION_GATE_POST_RUN,
    CompactionCheckpointState,
    take_checkpoint,
)
from prismclaw.engine.compression.zone_budget import ResolvedBudget
from prismclaw.engine.foundation.metrics import emit
from prismclaw.engine.state.state_protocol import normalize_state_payload
from prismclaw.schema.agent.context import ContextCompactor
from prismclaw.schema.agent.session import SessionContextState, SessionStateUpdate
from prismclaw.schema.content.compaction import (
    CompactionArtifact,
    CompactionBoundary,
    CompactionPreservedSegment,
    CompactResult,
    parse_compaction_artifact,
)
from prismclaw.schema.session.event_logger import SessionEventLogger
from prismclaw.schema.session.projection import SessionProjectionEngine
from prismclaw.schema.session.types import (
    SESSION_MEMORY_CUSTOM_TYPE,
    CompactionEntry,
    CustomEntry,
    generate_entry_id,
    now_iso,
)

logger = logging.getLogger(__name__)

_event_logger = SessionEventLogger()

MAX_COMPACTIONS_PER_SESSION: Final = 8
"""同一会话历史压缩次数上限，达到后进入 limit-reached，不再尝试压缩。"""

MAX_COMPACTION_RETRIES: Final = 2
"""单轮内压缩失败后的重试次数（首次失败后再试 2 次，共 3 次尝试）。"""

MAX_OVERFLOW_RETRY: Final = 1
"""溢出后「压缩 + 续跑」的许可次数；与上面的会话配额分开计数。"""

OVERFLOW_FILL_RATIO: Final = 0.99
"""填满型溢出判据：input + cache_read ≥ ratio × 毛窗口。"""

CONTEXT_LENGTH_ERROR_MARKERS: Final[tuple[str, ...]] = (
    "context length",
    "context_length",
    "context window",
    "maximum context",
    "prompt is too long",
    "input length",
)
"""报错型溢出的文案特征（小写比较）；限流文案必须先被排除。"""

RATE_LIMIT_TOKENS_MARKER: Final = "Too many tokens, please wait"
"""Bedrock 限流文案：含 tokens / too many，但不是上下文溢出，不得触发压缩。"""

MIN_INTERVAL_ENTRIES: Final = 25
"""同一会话两次历史压缩之间的冷却窗口，按 session-tree 条目数计。"""

MAX_CONSECUTIVE_FAILURES: Final = 3
"""自动压缩连续失败多少次后熔断。"""

GROWTH_P75_QUANTILE: Final = 0.75
"""per-turn 增长 delta 的 p75 分位点。"""

EMERGENCY_RATIO: Final = 0.90
"""紧急压缩阈值，分母是 history 预算 h。"""


@dataclass
class CompactionOutcome:
    ok: bool
    compacted: bool
    error_code: str | None = None
    error_message: str | None = None
    result: Any = None
    # 溢出救援专用：压缩成功且允许续跑时为 True。静默型溢出压完不重试，
    # 因此这里是 False —— 调用方不得把「压缩成功」等同于「可以再发一次请求」。
    retry_after: bool = False
    # 溢出形态（error / silent / filled）；非溢出路径为 None。
    overflow_form: str | None = None


# 溢出三形态

OVERFLOW_FORM_ERROR = "error"
OVERFLOW_FORM_SILENT = "silent"
OVERFLOW_FORM_FILLED = "filled"
OVERFLOW_FORM_NONE = "none"
"""溢出四分类的公开名字：调用方按名字分流，不猜字符串。"""


@dataclass(frozen=True, slots=True)
class OverflowSignal:
    """一次 LLM 调用暴露出的溢出证据。

    三个形态的证据来源不同，所以字段是并集而不是互斥的：

    - 报错型：``error_message``（provider 原文），无 usage。
    - 静默型：请求返回 ``stop`` 正常结束，但 ``input_tokens``（含 cache_read）已超毛窗口。
    - 填满型：``stop_reason == "length"`` 且 ``output_tokens == 0``，输入贴近窗口。

    ``model`` 是产生这份证据的模型；与当前模型不一致时证据无效（``same_model``）。
    """

    model: str
    error_message: str = ""
    stop_reason: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


def classify_overflow(signal: OverflowSignal, *, window: int) -> str:
    """把溢出证据归为 error / silent / filled / none 四类之一。

    判定顺序是规格的一部分：**限流必须先被排除**。Bedrock 的
    ``"Too many tokens, please wait"`` 含 "tokens"/"too many"，但那是速率限制，
    压缩既解决不了也会白白烧掉一次摘要调用，所以它一律归 ``none``。
    """
    message = signal.error_message.lower()
    if RATE_LIMIT_TOKENS_MARKER.lower() in message:
        return OVERFLOW_FORM_NONE
    if any(marker in message for marker in CONTEXT_LENGTH_ERROR_MARKERS):
        return OVERFLOW_FORM_ERROR
    if window <= 0:
        return OVERFLOW_FORM_NONE
    if signal.stop_reason == "stop" and signal.input_tokens > window:
        # 静默型：provider 认为请求正常结束，但输入已经越过毛窗口——
        # 下一个回合必然撑爆，所以压缩但**不重试**（重发只会再超一次）。
        return OVERFLOW_FORM_SILENT
    if (
        signal.stop_reason == "length"
        and signal.output_tokens == 0
        and signal.input_tokens >= int(OVERFLOW_FILL_RATIO * window)
    ):
        return OVERFLOW_FORM_FILLED
    return OVERFLOW_FORM_NONE


# 摘要门禁

_METRIC_SUMMARY_REJECTED = "compaction.summary_rejected"

# 摘要被拒的两种来源共用同一个 reason_code：SummaryEngine 的门禁（length /
# tool_call，有 provider 真实信号）与本层门禁（empty / missing_anchor）。
_REASON_SUMMARY_REJECTED = "summary_rejected"
# CompactionEntry.details 里的回退标记：这是「砍短的历史」，不是「压缩」。
_FALLBACK_TRUNCATE = "truncate"

# 拒绝原因标签。length / tool_call 由 summary_engine 用 provider 真实信号判定
# （finish_reason / tool_calls），本层只补一个只有压缩层才知道的判据：切口锚点。
_REJECT_EMPTY = "empty"
_REJECT_MISSING_ANCHOR = "missing_anchor"


def evaluate_summary_gate(*, summary: str, first_kept_entry_id: str | None) -> str | None:
    """落盘门禁中压缩层独有的两条判据，通过返回 None。

    - ``empty``：摘要为空，没有任何可结转的内容。
    - ``missing_anchor``：缺切口锚点（``firstKeptEntryId``），落盘后无法定位
      保留段起点。

    ``length`` 与 ``tool_call`` 不在这里判：那两条需要 provider 的
    ``finish_reason`` / ``tool_calls``，只有 ``SummaryEngine`` 拿得到，已由
    ``_enforce_summary_gate`` 在摘要生成处拒绝（同一个指标名、同一套标签）。
    """
    if not (summary or "").strip():
        return _REJECT_EMPTY
    if not first_kept_entry_id:
        return _REJECT_MISSING_ANCHOR
    return None


# 文件清单逐代继承

_READ_TOOL_NAMES: frozenset[str] = frozenset({"read"})
_WRITE_TOOL_NAMES: frozenset[str] = frozenset({"write", "edit", "multi_edit", "notebook_edit"})
_PATH_ARG_KEYS: tuple[str, ...] = ("file_path", "filePath", "path")


def _tool_call_file_path(arguments: object) -> str | None:
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except ValueError:
            return None
    if not isinstance(arguments, dict):
        return None
    for key in _PATH_ARG_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _generation_file_lists(
    messages: list[Any],
) -> tuple[set[str], set[str]]:
    """本代（本次被压缩的消息）里读过的文件 / 改过的文件。"""
    reads: set[str] = set()
    writes: set[str] = set()
    for message in messages:
        if not isinstance(message, dict):
            continue
        for call in message.get("tool_calls") or ():
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict):
                continue
            name = str(function.get("name") or "").lower()
            path = _tool_call_file_path(function.get("arguments"))
            if path is None:
                continue
            if name in _READ_TOOL_NAMES:
                reads.add(path)
            elif name in _WRITE_TOOL_NAMES:
                writes.add(path)
    return reads, writes


def inherit_compaction_prompt_inputs(
    *,
    tree: SessionTree,
    messages: list[Any],
    will_retry: bool,
) -> CompactionPromptInputs:
    """逐代继承文件清单：新一代 = 历史各代并集 ∪ 本代。

    只从 ``tree.get_branch()`` 读——那是本会话自己的祖先链，因此不会借用
    其它会话、其它分支或父会话的清单。读过的文件若在本代被修改，从
    read-files 移到 modified-files（同一文件不可能既是"仅读"又被改过）。
    """
    read_files: set[str] = set()
    modified_files: set[str] = set()
    for entry in tree.get_branch():
        if not isinstance(entry, CompactionEntry) or not entry.details:
            continue
        read_files.update(str(path) for path in entry.details.get("read_files") or ())
        modified_files.update(str(path) for path in entry.details.get("modified_files") or ())
    generation_reads, generation_writes = _generation_file_lists(messages)
    read_files |= generation_reads
    modified_files |= generation_writes
    read_files -= modified_files
    return CompactionPromptInputs(
        read_files=tuple(sorted(read_files)),
        modified_files=tuple(sorted(modified_files)),
        will_retry=will_retry,
    )


def render_file_list_block(inputs: CompactionPromptInputs) -> str | None:
    """把继承到的清单渲染成摘要请求里的结转指令；空清单返回 None。"""
    if not inputs.read_files and not inputs.modified_files:
        return None
    lines = ["[压缩前必须原样结转的文件清单——逐条保留，不要删减或改写路径。]"]
    if inputs.read_files:
        lines.append("<read-files>")
        lines.extend(inputs.read_files)
        lines.append("</read-files>")
    if inputs.modified_files:
        lines.append("<modified-files>")
        lines.extend(inputs.modified_files)
        lines.append("</modified-files>")
    return "\n".join(lines)


class _CompactionDeps(Protocol):
    """compression 层对 runner 依赖的最小视图。

    只声明本层**按名字实际访问**的成员，字段顺序即访问点顺序：

    - ``context_compactor``：运行时的 compactor 由 deps 懒加载（只读属性），
      本层只调用 ``.compact()``，不回写。
    - ``session_store``：提交 CompactionEntry。deps 侧是可选字段（无头装配
      可能没有），但压缩路径必须有——``_commit_tree_entry`` 里 fail fast。
    - ``config`` / ``ports``：配置与依赖反转出口。

    ``autocompact_breaker`` 与 ``on_compaction_node`` 曾在此声明，但两者都
    不是 deps 的属性：前者由 ``_resolve_breaker`` 从
    ``CompressionRuntimeState`` 重建（不再挂到 deps），后者从
    ``deps.callbacks.on_compaction_node`` 读。声明成 Protocol 成员只会让
    类型与运行时分叉，已删除。
    """

    @property
    def context_compactor(self) -> ContextCompactor: ...

    session_store: SessionStore | None
    config: AgentRunConfig
    # 依赖反转 ports——compression 通过此协议访问
    # execution/hooks/security 能力，避免反向 import。
    ports: ContextRuntimePorts


async def try_compaction(
    *,
    deps: _CompactionDeps,
    tree: SessionTree,
    request: RunRequest,
    query_loop_state: QueryLoopState,
    compression_runtime: CompressionRuntimeState,
    resolved_budget: ResolvedBudget,
    abort_event: asyncio.Event,
    force: bool,
    gate: str,
    reason: str,
    keep_recent_tokens: int,
    will_retry: bool = False,
    threshold_override: float | None = None,
) -> CompactionOutcome:
    # 熔断要在碰检查点 / 分发钩子之前就抛：连续失败 N 次后先报错、不再做无用功。
    # 熔断状态跨轮保留，一直在 ``prompt_too_long`` 上打转的会话下一轮也能立刻
    # 拿到干净的错误，而不是再消耗一次摘要调用。
    #
    # kill switch（``enable_autocompact_breaker``，默认开）：置 False 时整段跳过
    # 熔断检查，每次 ``try_compaction`` 都尝试压缩，不看历史失败次数。
    breaker = _resolve_breaker(compression_runtime)
    # deps.config.context.compaction.safety 由 pydantic schema 保证字段
    # 齐全（默认值见 CompactionSafetyConfig），无需防御式 getattr 深链。
    safety_cfg = deps.config.context.compaction.safety
    breaker_enabled = bool(safety_cfg.enable_autocompact_breaker)
    threshold = MAX_CONSECUTIVE_FAILURES
    if breaker_enabled and breaker.is_open(threshold):
        _emit_breaker_metric(_METRIC_AUTOCOMPACT_OPEN, breaker=breaker)
        deps.ports.raise_circuit_breaker(
            message=(
                f"自动压缩连续失败 {threshold} 次，需要人工介入"
                "（检查工具结果的增长情况，或重启会话）"
            )
        )

    # 会话级配额：次数取本会话自己的投影计数。它与「连续失败」（熔断）、
    # 「溢出续跑许可」（单次事件）是不同的量，三者分别计数、互不抵扣。
    used = SessionProjectionEngine(tree).history_compaction.get_count()
    if used >= MAX_COMPACTIONS_PER_SESSION:
        logger.warning(
            "history compaction limit reached: used=%d limit=%d",
            used,
            MAX_COMPACTIONS_PER_SESSION,
        )
        return CompactionOutcome(
            ok=False,
            compacted=False,
            error_code="limit-reached",
            error_message=(
                f"本会话已压缩 {used} 次（上限 {MAX_COMPACTIONS_PER_SESSION} 次），"
                "不再自动压缩。请新开一个会话继续，或手动精简上下文后再试。"
            ),
        )

    prompt_inputs = inherit_compaction_prompt_inputs(
        tree=tree,
        messages=query_loop_state.query_view.messages_for_query.messages,
        will_retry=will_retry,
    )
    base_messages = _query_messages_for_compaction(
        query_loop_state,
        tree=tree,
        prompt_inputs=prompt_inputs,
    )

    compaction_ctx = deps.ports.build_compaction_context(
        session_id=request.session_id,
        workspace_id=request.workspace_id,
        agent_id=request.agent_id,
        message_count=len(base_messages),
        tokens_before=estimate_messages_tokens(base_messages),
    )

    checkpoint = take_checkpoint(
        tree,
        state=CompactionCheckpointState(gate=gate, will_retry=will_retry, reason=reason),
    )
    await deps.ports.notify_before_compaction(compaction_ctx)
    pre_compact_result = await deps.ports.invoke_compaction_hooks(
        event="PRE_COMPACT",
        ctx=compaction_ctx,
    )
    if pre_compact_result is not None and pre_compact_result.outcome == "BLOCKING":
        logger.warning(
            "PRE_COMPACT hook blocked compaction: %s",
            pre_compact_result.system_message,
        )
        return CompactionOutcome(
            ok=False,
            compacted=False,
            error_code="hook_blocked",
            error_message=pre_compact_result.system_message or "PRE_COMPACT hook blocked",
        )

    _emit_breaker_metric(_METRIC_AUTOCOMPACT_TRIGGER, breaker=breaker)
    # 失败重试 ≤ MAX_COMPACTION_RETRIES。每次重试前都回滚检查点：
    # 压缩可以部分改树（ptl 截头、摘要落盘前的临时写），不先恢复就可能把
    # 上一次失败尝试的中间态当成本次输入。全部尝试失败后原历史保持不变，
    # 本轮继续跑（由调用方的 outcome.ok=False 分支处理）。
    max_attempts = 1 + MAX_COMPACTION_RETRIES
    for attempt_no in range(1, max_attempts + 1):
        compact_result = await _compact_with_ptl_retry(
            deps=deps,
            request=request,
            base_messages=base_messages,
            resolved_budget=resolved_budget,
            force=force,
            abort_event=abort_event,
            model=deps.config.context.compaction.model,
            threshold_override=threshold_override,
            keep_recent_tokens=keep_recent_tokens,
            will_retry=will_retry,
            breaker=breaker,
            checkpoint=checkpoint,
            compaction_ctx=compaction_ctx,
        )
        if compact_result.ok:
            break
        checkpoint.restore_into(tree)
        if compact_result.reason_code == _REASON_SUMMARY_REJECTED:
            # 门禁拒绝是结论，不是暂时性故障：同一份输入重试只会得到同一份
            # 半截摘要，白白多花三次调用。直接跳出，交给下面的纯截断回退。
            logger.warning(
                "compaction summary rejected (%s); skipping retries",
                compact_result.reason,
            )
            break
        logger.warning(
            "compaction attempt %d/%d failed: code=%s",
            attempt_no,
            max_attempts,
            compact_result.reason_code,
        )

    compaction_ctx.tokens_before = compact_result.tokens_before
    await deps.ports.notify_after_compaction(compaction_ctx, compact_result)
    post_compact_result = await deps.ports.invoke_compaction_hooks(
        event="POST_COMPACT",
        ctx=compaction_ctx,
        payload={
            "context": compaction_ctx,
            "result": compact_result,
        },
    )
    if post_compact_result is not None and post_compact_result.outcome != "SUCCESS":
        logger.warning(
            "POST_COMPACT hook returned outcome=%s system_message=%s",
            post_compact_result.outcome,
            post_compact_result.system_message,
        )

    if not compact_result.ok:
        checkpoint.restore_into(tree)
        if compact_result.reason_code == _REASON_SUMMARY_REJECTED:
            # 摘要这条路已被证明走不通（门禁拒绝，不是暂时性故障），但历史仍然
            # 超预算——再重试摘要只会得到同一份半截文本。按 token 缺口砍头。
            # 拒绝标签取结构化字段（与 metric 标签同源）；自由文本只作兜底标签，
            # 不参与任何行为判定。
            _emit_breaker_metric(
                _METRIC_AUTOCOMPACT_FAILURE,
                error_type=_REASON_SUMMARY_REJECTED,
                breaker=breaker,
            )
            fallback = await _truncate_history_fallback(
                deps=deps,
                tree=tree,
                query_loop_state=query_loop_state,
                resolved_budget=resolved_budget,
                prompt_inputs=prompt_inputs,
                gate=gate,
                reason=reason,
                rejection=(compact_result.details or {}).get("rejection_reason")
                or compact_result.reason
                or _REASON_SUMMARY_REJECTED,
            )
            # 熔断计的是「卡住」而不是「不够理想」：回退成功说明超预算已被解决，
            # 与正常压缩成功同等对待；回退也做不了（没得砍 / 未超预算）才是真的
            # 卡住，这时才计入连续失败。
            if fallback.ok:
                breaker.reset()
            else:
                breaker.increment()
            _persist_breaker_state(compression_runtime, breaker)
            _emit_breaker_metric(_METRIC_AUTOCOMPACT_GAUGE, breaker=breaker)
            return fallback
        breaker.increment()
        _persist_breaker_state(compression_runtime, breaker)
        _emit_breaker_metric(
            _METRIC_AUTOCOMPACT_FAILURE,
            error_type=str(compact_result.reason_code or "compaction_failed"),
            breaker=breaker,
        )
        _emit_breaker_metric(_METRIC_AUTOCOMPACT_GAUGE, breaker=breaker)
        return CompactionOutcome(
            ok=False,
            compacted=False,
            error_code=compact_result.reason_code or "compaction_failed",
            error_message=compact_result.reason or "compaction failed",
            result=compact_result,
        )

    # ── 落盘门禁 ──
    # 门禁不通过就**不落盘**：回滚检查点，原历史一字不改，交由调用方走纯截断
    # 回退。这里必须先于 soft_budget 后检与树提交——被拒绝的摘要不该参与
    # 任何后续判定，否则「拒绝落盘」会变成一句空话。
    rejection = evaluate_summary_gate(
        summary=compact_result.summary or "",
        first_kept_entry_id=compact_result.first_kept_entry_id,
    )
    if rejection is not None:
        checkpoint.restore_into(tree)
        emit(_METRIC_SUMMARY_REJECTED, 1.0, kind="counter", labels={"reason": rejection})
        logger.warning(
            "compaction summary rejected: reason=%s gate=%s will_retry=%s",
            rejection,
            gate,
            will_retry,
        )
        return await _truncate_history_fallback(
            deps=deps,
            tree=tree,
            query_loop_state=query_loop_state,
            resolved_budget=resolved_budget,
            prompt_inputs=prompt_inputs,
            gate=gate,
            reason=reason,
            rejection=rejection,
        )

    # Active soft-degrade check after compaction has had a chance to
    # shrink the prompt.  If the post-compaction token usage still
    # crosses the terminate ratio, raise SoftBudgetExhaustedError so the
    # runner stops dispatching new turns.  Overflow-rescue callers
    # pass force=True and skip this guard because they are already
    # dealing with an overflow.
    if not force:
        soft_budget_on = bool(safety_cfg.enable_soft_budget)
        if soft_budget_on:
            try:
                token_usage_after = compact_result.tokens_after
                if token_usage_after is None:
                    post_messages = (compact_result.details or {}).get("messages", [])
                    token_usage_after = estimate_messages_tokens(post_messages)
                # 软预算分母 = w - r，就是本轮预算对象的 effective_window，
                # 不回 registry 重算第二遍窗口。
                verdict = evaluate_soft_budget(
                    token_usage_after,
                    resolved_budget.effective_window,
                )
                maybe_raise_soft_budget_exhausted(verdict, enabled=soft_budget_on)
            except SoftBudgetExhaustedError:
                raise
            except Exception as exc:
                logger.debug("soft_budget.post_check_skipped err=%s", exc)

    if (
        compact_result.compacted
        and compact_result.validation is not None
        and not compact_result.validation.ok
    ):
        # The reference implementation's compaction has no hard semantic fidelity
        # gate. Downgrade to a non-blocking warning: the compaction is still
        # accepted and committed, but the loss is recorded for audit instead
        # of rolling back the work (which would drop a successful compaction
        # purely because a non-essential invariant was not restated). This
        # keeps the loop fully automatic — no human gate, no breaker trip.
        logger.warning(
            "semantic fidelity warning (non-blocking): %s",
            ", ".join(compact_result.validation.missing_invariants[:4]) or "validation failed",
        )
        _emit_breaker_metric(_METRIC_AUTOCOMPACT_GAUGE, breaker=breaker)

    if compact_result.compacted and compact_result.summary:
        # 确定性结转：LLM 摘要可能静默丢掉链完整性所依赖的段落
        # （Pending Tasks / 已作废条目），这里按结构补齐，不依赖 LLM 行为。
        prior_summary = _find_prior_compaction_summary(tree)
        if prior_summary:
            anchored = carry_forward_missing_sections(
                compact_result.summary,
                prior_summary,
            )
            if anchored != compact_result.summary:
                logger.info(
                    "carry-forward anchor applied: summary grew %d→%d chars",
                    len(compact_result.summary),
                    len(anchored),
                )
                compact_result = _patch_summary(compact_result, anchored)

        comp_entry_id = generate_entry_id(set(tree.entries.keys()))
        comp_entry = CompactionEntry(
            id=comp_entry_id,
            parent_id=tree.leaf_id,
            summary=compact_result.summary,
            first_kept_entry_id=compact_result.first_kept_entry_id or tree.leaf_id or "",
            tokens_before=compact_result.tokens_before,
            details=_compaction_entry_details(
                compact_result,
                compaction_entry_id=comp_entry_id,
                session_id=request.session_id,
                query_loop_state=query_loop_state,
                prompt_inputs=prompt_inputs,
                gate=gate,
                reason=reason,
            ),
        )
        await _commit_tree_entry(deps=deps, tree=tree, entry=comp_entry)
        # CompactionEntry bypasses tree_writer._append — publish
        # the compacted trajectory cell here (best-effort, never raises).
        try:
            _callbacks = getattr(deps, "callbacks", None)
            on_compaction_node = _callbacks.on_compaction_node if _callbacks is not None else None
            if callable(on_compaction_node):
                on_compaction_node(
                    tree,
                    entry_id=comp_entry_id,
                    summary=compact_result.summary,
                )
        except Exception:
            pass
        await _persist_session_memory_snapshot_for_compaction(
            deps=deps,
            tree=tree,
            session_id=request.session_id,
            compact_result=compact_result,
        )
        # Success resets the consecutive-failure counter so a
        # single successful compaction unblocks the session.  We
        # also flush the reset to the persisted runtime state.
        breaker.reset()
        _persist_breaker_state(compression_runtime, breaker)
        # Persist the summary text so the next compaction can use
        # the session-memory bypass instead of calling the LLM again.
        if compact_result.summary:
            _persist_summary_text(compression_runtime, compact_result.summary)
        _emit_breaker_metric(_METRIC_AUTOCOMPACT_SUCCESS, breaker=breaker)
        _emit_breaker_metric(_METRIC_AUTOCOMPACT_GAUGE, breaker=breaker)
        return CompactionOutcome(ok=True, compacted=True, result=compact_result)

    return CompactionOutcome(ok=True, compacted=False, result=compact_result)


# 纯截断回退


def _first_kept_message_index(history: list[Any], kept: list[Any]) -> int | None:
    """截断结果里第一条**真实**消息在原文中的下标。

    按对象身份比对：``truncate_head_for_ptl_retry`` 只是切片，保留下来的消息
    与历史里的是同一批 dict。开头那条合成的 user 锚点不在历史里，自动跳过。
    """
    positions = {id(message): index for index, message in enumerate(history)}
    for message in kept:
        index = positions.get(id(message))
        if index is not None:
            return index
    return None


def _snap_to_user_index(messages: list[Any], start: int) -> int | None:
    """把切口向前对齐到 user 消息。

    历史以 assistant 开头会被 provider 直接拒绝，所以宁可多砍一轮，也不能
    让回退后的历史从 assistant 开始。找不到 user 说明没得砍，返回 None。
    """
    for index in range(start, len(messages)):
        message = messages[index]
        if isinstance(message, dict) and message.get("role") == "user":
            return index
    return None


def _truncation_entry_details(
    *,
    tokens_before: int,
    tokens_after: int,
    prompt_inputs: CompactionPromptInputs,
    gate: str,
    reason: str,
    rejection: str,
) -> dict[str, Any]:
    """回退条目的 details：明确标出「这是截断，不是压缩」，且没有摘要文本。"""
    return {
        # 与正常压缩区分：正常条目没有 fallback 键，summary_text 是摘要正文。
        "fallback": _FALLBACK_TRUNCATE,
        # reason_code 与返回的 CompactResult 保持一致（都写 "compacted"）：同一个
        # 产物不该在两处说两种话。「为什么是截断」由 fallback / rejection 表达。
        "reason_code": "compacted",
        "rejection": rejection,
        "gate": gate,
        "reason": reason,
        "will_retry": False,
        "read_files": list(prompt_inputs.read_files),
        "modified_files": list(prompt_inputs.modified_files),
        "tokens_before": tokens_before,
        "tokens_after": tokens_after,
        "summary_text": "",
    }


async def _truncate_history_fallback(
    *,
    deps: _CompactionDeps,
    tree: SessionTree,
    query_loop_state: QueryLoopState,
    resolved_budget: ResolvedBudget,
    prompt_inputs: CompactionPromptInputs,
    gate: str,
    reason: str,
    rejection: str,
) -> CompactionOutcome:
    """纯截断回退：不依赖 LLM，按 token 缺口砍掉最早的 API 轮。

    只在摘要被拒时走这条路。超时 / provider 错误 / abort 是暂时性故障，下一轮
    重试可能成功，贸然砍历史是破坏性操作，所以那些原因一律不走这里。

    产物是**砍短的历史**，不是假摘要：CompactionEntry.summary 为空串，
    投影层据此渲染一条「早期对话因超窗口被丢弃、细节不可恢复」的提示
    （``MessageProjector.build_runtime_meta_messages``），不会产出一段伪造的摘要文本。

    切分复用 ``truncate_head_for_ptl_retry``：它按 API 轮整组丢弃，
    tool_use / tool_result 配对不变量由它保证；本函数只负责把切口对齐到
    user 消息（历史以 assistant 开头会被 provider 拒绝）并落库。
    """
    history = list(query_loop_state.query_view.messages_for_query.messages)
    tokens_before = estimate_messages_tokens(history)
    token_gap = tokens_before - resolved_budget.history
    if token_gap <= 0:
        # 摘要被拒但历史没超预算：不需要破坏性操作，保持原样。
        return CompactionOutcome(
            ok=False,
            compacted=False,
            error_code=_REASON_SUMMARY_REJECTED,
            error_message=f"摘要被拒（{rejection}），历史未超预算，无需截断",
        )

    kept = truncate_head_for_ptl_retry(
        history, token_gap, keep_recent=resolved_budget.keep_recent
    )
    start = _first_kept_message_index(history, kept)
    if start is None or start == 0:
        logger.warning(
            "truncation fallback skipped: nothing dropped (gap=%d tokens=%d)",
            token_gap,
            tokens_before,
        )
        return CompactionOutcome(
            ok=False,
            compacted=False,
            error_code=_REASON_SUMMARY_REJECTED,
            error_message=f"摘要被拒（{rejection}），但没有可安全丢弃的整轮消息",
        )
    snapped = _snap_to_user_index(history, start)
    if snapped is None:
        logger.warning("truncation fallback skipped: no user message after cut index %d", start)
        return CompactionOutcome(
            ok=False,
            compacted=False,
            error_code=_REASON_SUMMARY_REJECTED,
            error_message=f"摘要被拒（{rejection}），切口之后没有 user 轮，放弃截断",
        )

    first_kept_entry_id = _message_entry_id(history[snapped])
    if not first_kept_entry_id:
        logger.warning("truncation fallback skipped: cut message has no __entry_id__")
        return CompactionOutcome(
            ok=False,
            compacted=False,
            error_code=_REASON_SUMMARY_REJECTED,
            error_message=f"摘要被拒（{rejection}），切口无法定位到会话条目，放弃截断",
        )

    tokens_after = estimate_messages_tokens(history[snapped:])
    details = _truncation_entry_details(
        tokens_before=tokens_before,
        tokens_after=tokens_after,
        prompt_inputs=prompt_inputs,
        gate=gate,
        reason=reason,
        rejection=rejection,
    )
    entry = CompactionEntry(
        id=generate_entry_id(set(tree.entries.keys())),
        parent_id=tree.leaf_id,
        # 空摘要：回退不伪造摘要，投影层据此渲染「历史被截断」的提示而非摘要。
        summary="",
        first_kept_entry_id=first_kept_entry_id,
        tokens_before=tokens_before,
        details=details,
    )
    await _commit_tree_entry(deps=deps, tree=tree, entry=entry)
    logger.warning(
        "history truncated (pure fallback): rejection=%s tokens %d→%d (budget=%d) kept_from=%s",
        rejection,
        tokens_before,
        tokens_after,
        resolved_budget.history,
        first_kept_entry_id,
    )
    return CompactionOutcome(
        ok=True,
        compacted=True,
        result=CompactResult(
            ok=True,
            compacted=True,
            reason=f"pure truncation fallback after summary rejection ({rejection})",
            reason_code="compacted",
            summary=None,
            first_kept_entry_id=first_kept_entry_id,
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            details={"fallback": _FALLBACK_TRUNCATE, "rejection": rejection},
        ),
    )


def _compaction_entry_details(
    compact_result: CompactResult,
    *,
    compaction_entry_id: str,
    session_id: str,
    query_loop_state: QueryLoopState,
    prompt_inputs: CompactionPromptInputs,
    gate: str,
    reason: str,
) -> dict[str, Any]:
    """CompactionEntry.details：工件元数据 + 逐代继承所需的文件清单 + 本次闸/原因。

    文件清单必须存在**每一代**的 details 里：下一代继承时只读
    祖先链上的 ``read_files`` / ``modified_files``，本代不写就等于代际断链。
    因此即使没有工件（artifact 为 None），也要落最小的 details。
    """
    artifact = parse_compaction_artifact(compact_result.details)
    merged: dict[str, Any] = {}
    if artifact is not None:
        artifact = _finalize_history_artifact_boundary(
            artifact,
            compaction_entry_id=compaction_entry_id,
            session_id=session_id,
            first_kept_entry_id=compact_result.first_kept_entry_id,
            query_loop_state=query_loop_state,
        )
        merged = artifact.to_metadata_dict()
    merged.setdefault("tokens_before", compact_result.tokens_before)
    merged.setdefault("tokens_after", compact_result.tokens_after)
    merged.setdefault("reason_code", compact_result.reason_code)
    merged.setdefault("summary_text", compact_result.summary)
    merged["read_files"] = list(prompt_inputs.read_files)
    merged["modified_files"] = list(prompt_inputs.modified_files)
    merged["will_retry"] = prompt_inputs.will_retry
    merged["gate"] = gate
    merged["reason"] = reason
    # 续接语随产物一起落盘：渲染层在 schema，不能反向 import
    # engine.compression，所以文案必须存在 details 里、由渲染层只读字符串。
    # 语气由 prompt_inputs.will_retry 单点决定（与上面 will_retry 同源，不再推导一次）。
    merged["continuation"] = build_continuation_phrase(will_retry=prompt_inputs.will_retry)
    return merged


def _finalize_history_artifact_boundary(
    artifact: CompactionArtifact,
    *,
    compaction_entry_id: str,
    session_id: str,
    first_kept_entry_id: str | None,
    query_loop_state: QueryLoopState,
) -> CompactionArtifact:
    if getattr(artifact, "artifact_type", None) != "history_compaction_summary":
        return artifact
    boundary = artifact.boundary or CompactionBoundary()
    source_messages = query_loop_state.query_view.source_messages.messages
    source_entry_ids = [
        entry_id
        for entry_id in (_message_entry_id(message) for message in source_messages)
        if entry_id is not None
    ]
    preserved_segment = boundary.preserved_segment
    if first_kept_entry_id and source_entry_ids:
        preserved_segment = CompactionPreservedSegment(
            head_entry_id=first_kept_entry_id,
            anchor_entry_id=compaction_entry_id,
            tail_entry_id=source_entry_ids[-1],
        )
    next_boundary = boundary.model_copy(
        update={
            "boundary_entry_id": compaction_entry_id,
            "session_id": boundary.session_id or session_id,
            "source_head_entry_id": boundary.source_head_entry_id
            or (source_entry_ids[0] if source_entry_ids else None),
            "source_tail_entry_id": boundary.source_tail_entry_id
            or (source_entry_ids[-1] if source_entry_ids else None),
            "first_kept_entry_id": boundary.first_kept_entry_id or first_kept_entry_id,
            "preserved_segment": preserved_segment,
        }
    )
    return artifact.model_copy(update={"boundary": next_boundary})


def _message_entry_id(message: object) -> str | None:
    if not isinstance(message, dict):
        return None
    entry_id = message.get("__entry_id__")
    return entry_id if isinstance(entry_id, str) and entry_id else None


async def _persist_session_memory_snapshot_for_compaction(
    *,
    deps: _CompactionDeps,
    tree: SessionTree,
    session_id: str,
    compact_result: CompactResult,
) -> None:
    artifact = parse_compaction_artifact(compact_result.details)
    if artifact is None or artifact.artifact_type != "history_compaction_summary":
        return
    payload = normalize_state_payload(getattr(artifact, "state_updates", None))
    if not any(payload.values()):
        return
    current = SessionProjectionEngine(tree).get_latest_session_memory_state()
    next_state = (
        current.model_copy(deep=True)
        if current is not None
        else SessionContextState(session_id=session_id)
    )
    next_state.apply_update(SessionStateUpdate.model_validate(payload))
    snapshot = next_state.model_dump(mode="json")
    if current is not None and current.model_dump(mode="json") == snapshot:
        return
    entry = CustomEntry(
        id=generate_entry_id(set(tree.entries.keys())),
        parent_id=tree.leaf_id,
        timestamp=now_iso(),
        custom_type=SESSION_MEMORY_CUSTOM_TYPE,
        data=snapshot,
    )
    await _commit_tree_entry(deps=deps, tree=tree, entry=entry)


async def _commit_tree_entry(
    *, deps: _CompactionDeps, tree: SessionTree, entry: SessionEntry
) -> None:
    """Commit a non-message entry (CompactionEntry / session-memory snapshot)
    via entry_updated AND sync the in-memory tree.

    Without the in-memory sync, tree.leaf_id stays at the pre-commit value:
    the next _append() parents onto the stale leaf, the committed entry is
    orphaned on the parent chain, and a fresh load() drops it from
    get_branch() — the compaction summary would never reach the LLM again
    (long-conversation amnesia). Order is intentionally untouched: the Redis
    ENTRY_UPDATED projection does not append to order either, so the
    in-memory tree stays equivalent to a reloaded one.
    """
    store = deps.session_store
    if store is None:
        # CompactionEntry 必须经 store 提交（与 tree_writer 同口径 fail fast）。
        # 静默放行会让压缩在内存里「成功」而落盘为零：下一轮从旧树重建、再压
        # 一次，摘要永远到不了 LLM，日志里却全是成功。
        raise RuntimeError("session_store 未配置，无法提交压缩条目")
    event = _event_logger.entry_updated(tree.header.id, entry, leaf_id=entry.id)
    await store.commit_events([event])
    if entry.id not in tree.entries:
        tree.entries[entry.id] = entry
    tree.leaf_id = entry.id


async def maybe_pretrim_history(
    *,
    deps: _CompactionDeps,
    tree: SessionTree,
    request: RunRequest,
    query_loop_state: QueryLoopState,
    compression_runtime: CompressionRuntimeState,
    resolved_budget: ResolvedBudget,
    history_tokens: int,
    abort_event: asyncio.Event,
    keep_recent_tokens: int,
    compaction_policy: TaskCompactionPolicy | None = None,
    history_assessment: HistoryCompactionAssessment | None = None,
    reason: str = "working_set",
) -> CompactionOutcome | None:
    """自动预裁剪（post_run 闸）。

    默认 ``reason="working_set"``（占用越过工作集阈值）；编排层的预测分支会显式
    传 ``reason="predictive"``。这两个值都是合法 reasons，写进
    检查点与 CompactionEntry.details，供事件日志复盘。
    """
    if resolved_budget.history <= 0:
        return None
    if history_assessment is not None:
        if not history_assessment.should_compact:
            return None
        threshold_override = history_assessment.threshold_override
    else:
        threshold_override = None
        trigger_budget = resolved_budget.history
        if compaction_policy is not None:
            threshold_override = compaction_policy.threshold_override
            trigger_budget = compaction_policy.pretrim_trigger_tokens or resolved_budget.history
        if history_tokens <= trigger_budget:
            return None
    if history_tokens <= 0:
        return None
    # 冷却：压完但几乎没减下来（摘要过大 / 保留段过重）会在下一轮立刻再次
    # 触发，等于每轮多烧一次摘要调用。距上次压缩不足 min_interval_entries 就
    # 跳过；超预算状态不被隐藏（下面的 WARNING 照发），工具循环的软预算闸
    # 仍在守着窗口。
    min_interval_entries = MIN_INTERVAL_ENTRIES
    if min_interval_entries > 0 and compression_runtime.last_compaction_entry_seq >= 0:
        entry_seq = len(tree.entries)
        elapsed = entry_seq - compression_runtime.last_compaction_entry_seq
        if 0 <= elapsed < min_interval_entries:
            # 预算事实按两档分别陈述：h 是硬预算，触发阈值可能
            # 低于它（compaction_policy.pretrim_trigger_tokens）。此前的文案
            # 一律写 "over budget"，在 history_tokens 未超硬预算时是假命题，
            # 会把排障引向错误的预算计算。
            logger.warning(
                "history compaction suppressed by cooldown: %d entries since last "
                "compaction (< %d). history_tokens=%d history_budget=%d over_hard_budget=%s "
                "stays visible this turn; soft-budget guards remain active.",
                elapsed,
                min_interval_entries,
                history_tokens,
                resolved_budget.history,
                history_tokens > resolved_budget.history,
            )
            return None
    outcome = await try_compaction(
        deps=deps,
        tree=tree,
        request=request,
        query_loop_state=query_loop_state,
        compression_runtime=compression_runtime,
        resolved_budget=resolved_budget,
        abort_event=abort_event,
        force=False,
        gate=COMPACTION_GATE_POST_RUN,
        reason=reason,
        will_retry=False,
        threshold_override=threshold_override,
        keep_recent_tokens=keep_recent_tokens,
    )
    if outcome is not None and outcome.ok and getattr(outcome, "compacted", False):
        compression_runtime.last_compaction_entry_seq = len(tree.entries)
    return outcome


async def recover_from_context_overflow(
    *,
    deps: _CompactionDeps,
    tree: SessionTree,
    request: RunRequest,
    query_loop_state: QueryLoopState,
    compression_runtime: CompressionRuntimeState,
    resolved_budget: ResolvedBudget,
    abort_event: asyncio.Event,
    signal: OverflowSignal,
    model: str,
    keep_recent_tokens: int,
) -> CompactionOutcome:
    """溢出救援：按三形态决定「压不压」与「压完能不能续跑」。

    契约（调用方必须按 ``retry_after`` 决定是否重发，不能只看 ``ok``）：

    - ``error`` / ``filled``：压缩后允许续跑，但**整会话只有 MAX_OVERFLOW_RETRY 次**
      许可（``AutocompactBreaker.try_acquire_overflow_retry``）。许可用尽即
      终态，失败也即终态——绝不循环重试。
    - ``silent``：压缩但**不续跑**。输入已经越过毛窗口，重发只会再超一次。
    - 非溢出（含限流文案）：直接拒绝，不压缩、不消耗许可。
    - ``same_model``：证据来自别的模型（fallback 换过模型）时一律不当成本模型的
      溢出——用 A 模型的窗口错误去压缩 B 模型的上下文只会误伤。

    续跑用的模型就是传入的 ``model``（与压缩判定同一个模型），不做模型切换。
    """
    if signal.model != model:
        logger.info(
            "overflow ignored: signal_model=%s current_model=%s (same_model violated)",
            signal.model,
            model,
        )
        return CompactionOutcome(
            ok=False,
            compacted=False,
            error_code="not_overflow",
            error_message=(
                f"溢出证据来自模型 {signal.model!r}，与当前模型 {model!r} 不同，不做压缩"
            ),
        )

    form = classify_overflow(signal, window=resolved_budget.window)
    if form == OVERFLOW_FORM_NONE:
        return CompactionOutcome(
            ok=False,
            compacted=False,
            error_code="not_overflow",
            error_message="不是上下文溢出（限流或普通错误），不触发压缩",
        )

    breaker = _resolve_breaker(compression_runtime)
    retry_after = form != OVERFLOW_FORM_SILENT
    if retry_after and not breaker.try_acquire_overflow_retry(MAX_OVERFLOW_RETRY):
        _persist_breaker_state(compression_runtime, breaker)
        return CompactionOutcome(
            ok=False,
            compacted=False,
            error_code="overflow_retry_exhausted",
            error_message=(
                f"本会话已用完 {MAX_OVERFLOW_RETRY} 次溢出续跑许可，本次不再续跑"
            ),
            overflow_form=form,
        )
    if retry_after:
        _persist_breaker_state(compression_runtime, breaker)

    outcome = await try_compaction(
        deps=deps,
        tree=tree,
        request=request,
        query_loop_state=query_loop_state,
        compression_runtime=compression_runtime,
        resolved_budget=resolved_budget,
        abort_event=abort_event,
        force=True,
        gate=COMPACTION_GATE_POST_RUN,
        reason="over_window",
        will_retry=retry_after,
        keep_recent_tokens=keep_recent_tokens,
    )
    # 压缩失败即停：许可已消耗但不再续跑，调用方拿 retry_after=False 走终态。
    return replace(
        outcome,
        retry_after=bool(outcome.ok and outcome.compacted and retry_after),
        overflow_form=form,
    )


def _find_prior_compaction_summary(tree: SessionTree) -> str | None:
    """Return the summary text of the latest CompactionEntry on this branch.

    Used by the carry-forward anchor to detect sections that the LLM
    dropped in the new summary and mechanically re-append them.

    只读 ``tree.get_branch()``——本会话自己的祖先链。不读 ``tree.entries``
    全表：那会把兄弟分支（另一条未经压缩的前缀）的摘要点也捞进来，让本轮
    摘要继承到不属于自己的内容。
    """
    for entry in reversed(tree.get_branch()):
        if isinstance(entry, CompactionEntry) and entry.summary:
            return entry.summary
    return None


def _patch_summary(result: CompactResult, new_summary: str) -> CompactResult:
    """Return a copy of *result* with the summary replaced.

    CompactResult may be a frozen/immutable dataclass in some
    configurations; model_copy handles both mutable and frozen.
    """
    try:
        return result.model_copy(update={"summary": new_summary})
    except AttributeError:
        result.summary = new_summary
        return result


def _query_messages_for_compaction(
    query_loop_state: QueryLoopState,
    tree: SessionTree | None = None,
    prompt_inputs: CompactionPromptInputs | None = None,
) -> list[Any]:
    """Messages fed into compaction.

    Must include the previous compaction summary (meta messages) rendered in
    its LLM form. Without it, a chained compaction only ever sees the tail
    since the previous cut — the earlier summary is silently dropped from
    the new one, i.e. progressive amnesia over long conversations.

    When *tree* is provided, the current Fact Sheet is prepended as an
    immutable context block — this guarantees key facts survive any
    number of chained compactions.

    When *prompt_inputs* is provided, its inherited file lists are rendered
    into a carry-forward instruction at the head — the summarizer must carry
    every path forward, otherwise the next generation inherits nothing.
    """
    message_set = query_loop_state.query_view.messages_for_query
    messages = list(message_set.messages)
    meta_messages = list(getattr(message_set, "meta_messages", None) or [])

    preamble: list[Any] = []
    if prompt_inputs is not None:
        file_block = render_file_list_block(prompt_inputs)
        if file_block is not None:
            preamble.append({"role": "user", "content": file_block})

    # --- Fact Sheet injection ---
    if tree is not None:
        try:
            from prismclaw.engine.compression.fact_sheet import (
                load_fact_sheet,
                render_fact_sheet_text,
            )

            facts = load_fact_sheet(tree)
            if facts:
                fact_text = render_fact_sheet_text(facts)
                preamble.append(
                    {
                        "role": "user",
                        "content": fact_text,
                    }
                )
        except Exception:
            pass  # Fact Sheet is best-effort; never block compaction

    if not meta_messages and not preamble:
        return messages
    from prismclaw.engine.context.projection_engine import render_system_reminder_content

    # 从 .session 子模块导入：包 __init__ 的惰性表中没有该符号，走包级导入会
    # 直接 ImportError（曾使 prepare_next_turn 的压缩路径整轮崩溃，会话执行中丢失）。
    from prismclaw.schema.agent.session import SystemReminderProjection

    rendered: list[Any] = list(preamble)
    for reminder in meta_messages:
        # Only persistent memory participates: budget warnings are transient
        # turn-scoped signals and must not leak into the summary.
        if not isinstance(reminder, SystemReminderProjection):
            continue
        if reminder.kind != "history_compaction_summary":
            continue
        rendered.append(
            {
                "role": "user",
                "content": (
                    "[既有压缩摘要——下方每一节都必须出现在"
                    "你的新摘要中。不要省略或替换任何一节，"
                    "请逐字结转每一节。]\n\n" + render_system_reminder_content(reminder)
                ),
            }
        )
    return [*rendered, *messages]


# Predictive Compaction


_METRIC_PREDICTIVE_TRIGGER = "compaction.predictive_triggered"


def predict_compaction_trigger(
    runtime: CompressionRuntimeState,
    current_tokens: int,
    trigger_budget: int,
    current_entry_seq: int,
    horizon: int = 3,
    min_samples: int = 4,
    min_interval_entries: int = 0,
    emergency_ratio: float = EMERGENCY_RATIO,
    history_budget: int = 0,
) -> bool:
    """Predict whether the trigger budget will be reached within *horizon* turns.

    Uses the p75 of observed per-turn growth deltas to project forward.
    Returns True when the projected token count >= trigger_budget.

    Three-tier threshold design:
    - **Predictive** (current < emergency): respects cooldown to avoid
      consecutive compactions that could lose information.
    - **Emergency** (current >= emergency_ratio × history_budget): bypasses
      cooldown because the token count is dangerously close to the hard
      budget — running over budget is worse than a slightly-too-early
      compaction.
    - **Passive** (current > history_budget): handled by the caller.

    Guards:
    - Returns False when fewer than *min_samples* snapshots exist.
    - Returns False when already over budget (let the passive path handle it).
    """
    snapshots = runtime.recent_history_tokens
    if len(snapshots) < min_samples:
        return False

    # ── Emergency valve ──
    # When token usage exceeds emergency_ratio × history_budget, bypass
    # cooldown and trigger immediately.  This prevents the scenario where
    # cooldown blocks a predictive compaction and the next turn injects a
    # large tool result that pushes tokens 15-18% over budget.
    #
    # emergency_threshold is based on history_budget (the hard limit), NOT
    # trigger_budget (the predictive threshold).  This ensures the three
    # tiers are strictly ordered:
    #   Predictive (75% of budget) < Emergency (90% of budget) < Passive (100%)
    if history_budget > 0:
        emergency_threshold = int(history_budget * emergency_ratio)
        if current_tokens >= emergency_threshold:
            with contextlib.suppress(Exception):
                emit(_METRIC_PREDICTIVE_TRIGGER, 1.0, kind="counter")
            return True

    # ── Predictive path (with cooldown) ──
    if runtime.last_compaction_entry_seq >= 0:
        interval = max(0, min_interval_entries)
        if interval > 0 and current_entry_seq - runtime.last_compaction_entry_seq < interval:
            return False
    if current_tokens >= trigger_budget:
        return False  # Already over — let the passive path handle it.

    deltas = [b - a for a, b in zip(snapshots, snapshots[1:], strict=False) if b > a]
    if len(deltas) < 3:
        return False
    p75 = sorted(deltas)[int(len(deltas) * GROWTH_P75_QUANTILE)]
    projected = current_tokens + p75 * horizon
    if projected >= trigger_budget:
        with contextlib.suppress(Exception):
            emit(_METRIC_PREDICTIVE_TRIGGER, 1.0, kind="counter")
        return True
    return False
