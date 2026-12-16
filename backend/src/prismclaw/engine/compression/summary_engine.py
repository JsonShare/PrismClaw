"""Summary engine — LLM/staged summarization and deterministic fallback rendering."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Final, Protocol

from prismclaw.engine.compression._compact_prompt import (
    _METRIC_COMPACT_OUTPUT_TOKENS,
    _METRIC_COMPACT_PROMPT_TOKENS,
    inject_no_tools_preamble,
    resolve_compact_prompt,
    strip_analysis_block,
)
from prismclaw.engine.compression.compaction import (
    build_summarizer_payload,
)
from prismclaw.engine.compression.hardening import (
    HARDENED_SUMMARIZER_SYSTEM_PROMPT,
    split_into_chunks,
    summarize_in_stages,
)
from prismclaw.engine.compression.zone_budget import UNKNOWN_WINDOW_TOKENS

_METRIC_SUMMARY_REJECTED = "compaction.summary_rejected"

# reason 标签：length（被 max_tokens 截断）/ tool_call（摘要里写了工具调用）。
# 门禁只看 provider 真实信号，不做文本形态猜测。
_REJECT_LENGTH = "length"
_REJECT_TOOL_CALL = "tool_call"

_STOP_REASON_LENGTH = "length"

# 摘要请求的缓存姿态：摘要是一次性产物，重复命中缓存没有收益，反而会把
# 压缩请求粘到主链路的前缀缓存键上，污染后续轮次的 cache_read。
_CACHE_RETENTION_NONE = "none"

SUMMARY_MAX_TOKENS_RATIO: Final = 0.8
"""摘要请求输出上限占输出预留 r 的比例：``min(ratio × r, model.max_output_tokens)``。"""

SUMMARY_MAX_TOKENS_RATIO_RETRY: Final = 0.5
"""重试轮的摘要输出上限比例；减半避免再次被截断。"""

FALLBACK_SUMMARY_RECENT_USER_MESSAGES: Final = 5
"""回退摘要保留的最近 user 消息条数。

尾切片 ``[-N:]``、编号起点 ``len - N + 1``、省略提示触发条件 ``len > N``、
"更早 N 条已省略"的计数 ``len - N`` 四处派生必须同源。
"""

FALLBACK_SUMMARY_USER_SNIPPET_CHARS: Final = 300
"""回退摘要里单条 user 消息的片段字符宽度（同时决定「被截断」提示的触发点）。"""

FALLBACK_SUMMARY_RECENT_ASSISTANT_MESSAGES: Final = 3
"""回退摘要保留的最近助手回复条数。

与 user 侧同理，四处派生同源。助手回复单条常带工具调用，条数比 user 侧更省。
"""

FALLBACK_SUMMARY_ASSISTANT_SNIPPET_CHARS: Final = 200
"""回退摘要里单条助手回复的片段字符宽度（正文之外还要带工具调用名）。"""


@dataclass(frozen=True, slots=True)
class SummaryResponse:
    """摘要调用的一次返回值。

    压缩层必须看到 provider 的 ``finish_reason`` 与工具调用，否则「摘要是否被
    截断」只能靠文本猜测。所以 callable 契约返回结构体而不是裸 ``str``。
    """

    text: str
    # 无缺省：门禁依赖这两个真实信号，允许省略就等于允许绕过长度/工具调用判据。
    stop_reason: str | None
    tool_calls: tuple[dict[str, Any], ...]


class SummaryRejectedError(Exception):
    """摘要未通过强度门禁。

    ``reason`` 是 ``compaction.summary_rejected{reason}`` 的标签值，也是上层
    选择回退路径的依据：被拒绝的摘要一律不落盘，原历史保持不变。
    """

    def __init__(self, reason: str) -> None:
        super().__init__(f"summary rejected: {reason}")
        self.reason = reason


class SummarizerCallable(Protocol):
    async def __call__(
        self,
        payload: list[dict[str, Any]],
        *,
        model: str | None = None,
        max_tokens: int | None = None,
        cache_retention: str = _CACHE_RETENTION_NONE,
    ) -> SummaryResponse: ...


def _summary_max_tokens(*, model: str | None, will_retry: bool) -> int:
    """摘要输出上限 = ratio × 输出预留 r。

    r 是 ``zone_budget.resolve`` 的几何量，本函数不另造基数：模型登记窗口
    缺失时用 ``UNKNOWN_WINDOW_TOKENS`` 走同一条几何。``model.max_output_tokens``
    的钳制在 client 侧（``max_output_tokens`` 只向下收紧），所以这里只给比例。
    """
    from prismclaw.engine.compression.zone_budget import resolve
    from prismclaw.engine.execution.request.model_fallback import (
        UnknownModelError,
        get_model_spec,
    )

    try:
        spec = get_model_spec(model or "")
    except UnknownModelError:
        # 未登记模型：走 UNKNOWN_WINDOW_TOKENS 的同一条几何，不另设基数。
        window, max_output = UNKNOWN_WINDOW_TOKENS, 0
    else:
        window, max_output = spec.context_window or UNKNOWN_WINDOW_TOKENS, spec.max_output_tokens
    ratio = SUMMARY_MAX_TOKENS_RATIO_RETRY if will_retry else SUMMARY_MAX_TOKENS_RATIO
    return int(ratio * resolve(window=int(window), max_output=int(max_output or 0)).reserve)


def _enforce_summary_gate(response: SummaryResponse) -> None:
    """强度门禁：被截断或带工具调用的摘要一律拒绝。

    判据全部来自 provider 的真实信号，不看文本形态：

    - ``stop_reason == "length"``：生成撞上 max_tokens 上限，摘要被截断。
    - ``tool_calls`` 非空：模型没按模板输出纯文本。``NO_TOOLS_PREAMBLE`` 是
      第一道防线（事前约束），这里是第二道（事后校验），两道都必须在。

    拒绝即抛 ``SummaryRejectedError``：调用链上没有任何一层会把半截摘要写进
    历史，原历史保持不变。
    """
    reason = None
    if response.stop_reason == _STOP_REASON_LENGTH:
        reason = _REJECT_LENGTH
    elif response.tool_calls:
        reason = _REJECT_TOOL_CALL
    if reason is None:
        return
    from prismclaw.engine.foundation.metrics import emit

    emit(_METRIC_SUMMARY_REJECTED, 1.0, kind="counter", labels={"reason": reason})
    raise SummaryRejectedError(reason)


class CompactionTimeoutError(Exception):
    pass


class CompactionAbortedError(Exception):
    pass


class SummaryEngine:
    def __init__(
        self,
        *,
        summarize: SummarizerCallable | None = None,
        compaction_timeout_s: float,
    ) -> None:
        self._summarize = summarize
        self._compaction_timeout_s = compaction_timeout_s

    async def summarize_messages(
        self,
        messages: list[dict[str, Any]],
        *,
        abort_event: asyncio.Event | None,
        model: str | None,
        will_retry: bool,
        chunk_token_budget: int,
    ) -> str:
        """压缩摘要入口。

        ``chunk_token_budget`` 由调用方按本轮几何派生（``keep_recent × 2/3``）后传入。
        它曾是构造期配置：``DefaultContextEngine`` 在装配时还不知道本轮激活模型的
        窗口，只能填一个固定 8000，于是小窗口模型会拿到"单块 = 整个窗口"的预算，
        分块摘要静默退化为一次性全文摘要。
        """
        if self._summarize is None:
            return fallback_summary(messages)
        return await self._run_summarizer_guarded(
            messages,
            abort_event=abort_event,
            model=model,
            will_retry=will_retry,
            chunk_token_budget=chunk_token_budget,
        )

    async def _run_summarizer_guarded(
        self,
        messages: list[dict[str, Any]],
        *,
        abort_event: asyncio.Event | None,
        model: str | None,
        will_retry: bool,
        chunk_token_budget: int,
    ) -> str:
        from prismclaw.engine.foundation.runtime_util import (
            AgentAbortedError,
            AgentTimeoutError,
            with_safety_timeout,
        )

        summarize_fn = self._summarize
        max_tokens = _summary_max_tokens(model=model, will_retry=will_retry)

        async def _one_stage(payload: list[dict[str, Any]]) -> str:
            assert summarize_fn is not None
            compact_prompt = resolve_compact_prompt()
            effective_payload = build_summarizer_payload(
                payload,
                system_prompt=compact_prompt or HARDENED_SUMMARIZER_SYSTEM_PROMPT,
            )
            # 摘要器永不调工具：不变量，不留开关。
            effective_payload = inject_no_tools_preamble(effective_payload)
            from prismclaw.engine.foundation.metrics import emit

            try:
                from prismclaw.engine.foundation.telemetry.token_metrics import (
                    estimate_message_tokens,
                )

                prompt_tokens_est = max(
                    1,
                    estimate_message_tokens(list(effective_payload)),
                )
                emit(
                    _METRIC_COMPACT_PROMPT_TOKENS,
                    float(prompt_tokens_est),
                    kind="histogram",
                )
            except Exception:
                pass
            response = await summarize_fn(
                effective_payload,
                model=model,
                max_tokens=max_tokens,
                cache_retention=_CACHE_RETENTION_NONE,
            )
            # 门禁在估算之前：被拒绝的摘要不进任何下游计数，也不落盘。
            _enforce_summary_gate(response)
            try:
                from prismclaw.schema.shared import estimate_tokens

                output_tokens_est = estimate_tokens(response.text)
                emit(
                    _METRIC_COMPACT_OUTPUT_TOKENS,
                    float(output_tokens_est),
                    kind="histogram",
                )
            except Exception:
                pass
            return response.text

        chunks = split_into_chunks(messages, chunk_token_budget=chunk_token_budget)

        async def _run() -> str:
            if len(chunks) <= 1:
                return await _one_stage(messages)
            return await summarize_in_stages(
                messages,
                summarizer=_one_stage,
                chunk_token_budget=chunk_token_budget,
            )

        try:
            summary = await with_safety_timeout(
                _run,
                timeout_s=self._compaction_timeout_s,
                abort_event=abort_event,
                kind="compaction",
            )
        except AgentTimeoutError as te:
            raise CompactionTimeoutError() from te
        except AgentAbortedError as ae:
            raise CompactionAbortedError() from ae
        # 剥离 <analysis> 草稿块是不变量：摘要会被存进 L4 归档并注入下一轮，
        # 混进一段推理草稿的代价远高于误删一段"本来不该出现"的块。
        return strip_analysis_block(summary)


def fallback_summary(messages: list[dict[str, Any]]) -> str:
    from prismclaw.schema.shared import extract_text_from_content

    lines = [f"[summary of {len(messages)} prior messages]"]

    user_msgs: list[dict[str, Any]] = []
    assistant_msgs: list[dict[str, Any]] = []
    tool_results: list[dict[str, Any]] = []

    for m in messages:
        role = m.get("role", "")
        if role == "user":
            user_msgs.append(m)
        elif role == "assistant":
            assistant_msgs.append(m)
        elif role == "tool":
            tool_results.append(m)

    if user_msgs:
        lines.append(f"\n### User messages ({len(user_msgs)} total):")
        user_start = max(1, len(user_msgs) - FALLBACK_SUMMARY_RECENT_USER_MESSAGES + 1)
        for i, m in enumerate(user_msgs[-FALLBACK_SUMMARY_RECENT_USER_MESSAGES:], user_start):
            text = extract_text_from_content(m.get("content"))
            if text:
                snippet = text[:FALLBACK_SUMMARY_USER_SNIPPET_CHARS].replace("\n", " ")
                if len(text) > FALLBACK_SUMMARY_USER_SNIPPET_CHARS:
                    snippet += f"... ({len(text)} chars total)"
                lines.append(f"  {i}. {snippet}")
        if len(user_msgs) > FALLBACK_SUMMARY_RECENT_USER_MESSAGES:
            omitted_user = len(user_msgs) - FALLBACK_SUMMARY_RECENT_USER_MESSAGES
            lines.append(f"  ... ({omitted_user} earlier user messages)")

    if assistant_msgs:
        lines.append(f"\n### Assistant responses ({len(assistant_msgs)} total):")
        assistant_start = max(
            1, len(assistant_msgs) - FALLBACK_SUMMARY_RECENT_ASSISTANT_MESSAGES + 1
        )
        for i, m in enumerate(
            assistant_msgs[-FALLBACK_SUMMARY_RECENT_ASSISTANT_MESSAGES:], assistant_start
        ):
            text = extract_text_from_content(m.get("content"))
            tool_calls = m.get("tool_calls", [])
            parts = []
            if text:
                snippet = text[:FALLBACK_SUMMARY_ASSISTANT_SNIPPET_CHARS].replace("\n", " ")
                if len(text) > FALLBACK_SUMMARY_ASSISTANT_SNIPPET_CHARS:
                    snippet += f"... ({len(text)} chars)"
                parts.append(snippet)
            if tool_calls:
                call_names = []
                for tc in tool_calls:
                    fn = ((tc or {}).get("function") or {}).get("name", "?")
                    call_names.append(fn)
                parts.append(f"[calls: {', '.join(call_names)}]")
            if parts:
                lines.append(f"  {i}. {' | '.join(parts)}")
        if len(assistant_msgs) > FALLBACK_SUMMARY_RECENT_ASSISTANT_MESSAGES:
            omitted_assistant = len(assistant_msgs) - FALLBACK_SUMMARY_RECENT_ASSISTANT_MESSAGES
            lines.append(f"  ……（更早的 {omitted_assistant} 条助手回复已省略）")

    if tool_results:
        lines.append(f"\n### 工具结果（共 {len(tool_results)} 条）")
        lines.append("  [工具结果已被压缩——如需细节，请用特定工具重新查询]")

    lines.append("\n### 完整压缩产物中保留的关键标识符：")
    lines.append("  （路径、哈希与文件引用已单独保留）")

    return "\n".join(lines)
