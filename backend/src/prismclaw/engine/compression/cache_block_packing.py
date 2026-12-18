from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Protocol

from prismclaw.schema.agent.data_types import CacheStrategySnapshot
from prismclaw.schema.content.context import ContextBlock, ContextPackLayout
from prismclaw.schema.content.replacement_state import ReplacementDecisionState
from prismclaw.schema.llm.cache_types import EPHEMERAL_CACHE_CONTROL

_ANTHROPIC_PREFIXES = (
    "anthropic/",
    "claude-",
    "bedrock/anthropic.",
    "vertex_ai/claude-",
)
MIN_CACHE_TOKENS = 1024

MAX_CACHE_BREAKPOINTS = 2
"""静态段 ``cache_control`` 断点上限：静态 2 + 会话尾 2 = 请求级 4 上限
（Anthropic 硬限），静态断点与会话尾断点（``inject_cache_control_breakpoints``,
自带上限 2）共享同一额度——改动任一侧的上限须同步另一侧。
"""


@dataclass(frozen=True)
class CacheSegment:
    """一个静态段 = 一个独立缓存段（不与相邻段合并）。

    每段独立成段后，断点由累计 token 规则决定（见 ``cache_breakpoints``），
    段边界不再是缓存边界——sources/estimated_tokens/cacheable 语义保留，
    供断点计算与观测字段使用。
    """

    text: str
    cacheable: bool
    estimated_tokens: int
    sources: tuple[str, ...]


def cache_breakpoints(
    segments: list[CacheSegment],
    *,
    min_cache_tokens: int,
) -> list[tuple[int, int, int]]:
    """静态段断点：累计 token 规则。

    返回 ``[(段下标, 自上一断点累计 token, 断点前缀总长), …]``。
    自上一个断点起逐段累计估算 token，累计 ≥ ``min_cache_tokens`` 才在该段末
    打 ``cache_control``，打点后重新计数。语义依据：Anthropic 的最低缓存长度
    约束是「**缓存前缀总长** ≥ 最小 token」，不是「单段 ≥ 最小 token」——
    旧实现按单段判定，小段永远攒不出断点；改为累计既符合规范，又保证每个
    断点至少带来 ``min_cache_tokens`` 的新增缓存内容，断点不会过密。
    断点只落在 ``cacheable`` 段上；上限 ``MAX_CACHE_BREAKPOINTS`` 个
    （静态 2 + 会话尾 2 共享请求级 4 的 Anthropic 硬限，见该常量注释）。
    """
    breakpoints: list[tuple[int, int, int]] = []
    accumulated = 0
    prefix_total = 0
    for index, segment in enumerate(segments):
        accumulated += segment.estimated_tokens
        prefix_total += segment.estimated_tokens
        if not segment.cacheable:
            continue
        if accumulated >= min_cache_tokens and len(breakpoints) < MAX_CACHE_BREAKPOINTS:
            breakpoints.append((index, accumulated, prefix_total))
            accumulated = 0
    return breakpoints


class CachePackingAdapter(Protocol):
    def pack(
        self,
        *,
        static_segments: list[CacheSegment],
        trailing_parts: list[str],
    ) -> str | list[dict[str, Any]]: ...


class FlatStringCacheAdapter:
    def pack(
        self,
        *,
        static_segments: list[CacheSegment],
        trailing_parts: list[str],
    ) -> str:
        parts = [segment.text for segment in static_segments if segment.text]
        parts.extend(part for part in trailing_parts if part)
        return "\n\n".join(parts)


class AnthropicCacheAdapter:
    def __init__(self, *, min_cache_tokens: int = MIN_CACHE_TOKENS) -> None:
        self._min_cache_tokens = min_cache_tokens
        self._fallback = FlatStringCacheAdapter()

    def pack(
        self,
        *,
        static_segments: list[CacheSegment],
        trailing_parts: list[str],
    ) -> str | list[dict[str, Any]]:
        breakpoint_indexes = {
            index
            for index, _increment, _prefix in cache_breakpoints(
                static_segments,
                min_cache_tokens=self._min_cache_tokens,
            )
        }
        blocks: list[dict[str, Any]] = []

        def _append_text(text: str, *, cache_break: bool) -> None:
            # 非首个 block 的 text 前置 "\n\n"：flat 路径用 "\n\n".join 拼段，
            # blocks 路径由 provider 顺序拼接 block.text——段间分隔符必须由
            # block 自带，concat(blocks) 才与 flat 文本逐字节一致（合并时代
            # 段间丢 "\n\n" 的回归：`</a><b>` vs `</a>\n\n<b>`）。断点仍落
            # 段末 block，缓存前缀与 flat 字节前缀同一。
            block: dict[str, Any] = {
                "type": "text",
                "text": text if not blocks else "\n\n" + text,
            }
            if cache_break:
                block["cache_control"] = EPHEMERAL_CACHE_CONTROL
            blocks.append(block)

        for index, segment in enumerate(static_segments):
            if not segment.text:
                continue
            _append_text(segment.text, cache_break=index in breakpoint_indexes)

        trailing_text = "\n\n".join(part for part in trailing_parts if part)
        if trailing_text:
            _append_text(trailing_text, cache_break=False)

        if not breakpoint_indexes:
            return self._fallback.pack(
                static_segments=static_segments,
                trailing_parts=trailing_parts,
            )
        return blocks


class CacheBlockPacker:
    def __init__(self, *, min_cache_tokens: int = MIN_CACHE_TOKENS) -> None:
        self._min_cache_tokens = min_cache_tokens

    def pack(
        self,
        *,
        plan: ContextPackLayout,
        model: str,
    ) -> str | list[dict[str, Any]]:
        static_segments, trailing_parts, adapter_name = self._prepare(
            plan=plan,
            model=model,
        )
        adapter = self._adapter_for_name(adapter_name)
        return adapter.pack(
            static_segments=static_segments,
            trailing_parts=trailing_parts,
        )

    def describe_strategy(
        self,
        *,
        plan: ContextPackLayout,
        model: str,
        replacement_state: ReplacementDecisionState | None = None,
    ) -> CacheStrategySnapshot:
        static_segments, trailing_parts, adapter_name = self._prepare(
            plan=plan,
            model=model,
        )
        current_model_supports_cache_blocks = is_anthropic_model(model)
        breakpoints = (
            cache_breakpoints(
                static_segments,
                min_cache_tokens=self._min_cache_tokens,
            )
            if adapter_name == "anthropic"
            else []
        )
        cacheable_segments = sum(1 for segment in static_segments if segment.cacheable)
        strategy_kind = (
            "anthropic_cache_blocks"
            if adapter_name == "anthropic" and breakpoints
            else "flat_string"
        )
        digest_input = [f"{int(segment.cacheable)}:{segment.text}" for segment in static_segments]
        static_digest = hashlib.sha1("\n--SEG--\n".join(digest_input).encode("utf-8")).hexdigest()[
            :16
        ]
        replacement_state_digest = (
            replacement_state.state_digest() if replacement_state is not None else None
        )

        return CacheStrategySnapshot(
            strategy_kind=strategy_kind,
            provider_adapter=adapter_name,
            static_digest=static_digest,
            static_segment_count=len(static_segments),
            cacheable_segment_count=cacheable_segments,
            # 断点观测：真实打点数（上限 MAX_CACHE_BREAKPOINTS=2，与会话尾
            # 断点共享请求级 4 的硬限）、各断点自上一断点的累计 token（规则判据）、
            # 各断点的前缀总长（Anthropic 最低缓存长度判据）。
            cache_breakpoint_count=len(breakpoints),
            breakpoint_increment_tokens=tuple(inc for _idx, inc, _prefix in breakpoints),
            breakpoint_prefix_tokens=tuple(prefix for _idx, _inc, prefix in breakpoints),
            trailing_part_count=len([part for part in trailing_parts if part]),
            model_supports_cache_blocks=current_model_supports_cache_blocks,
            replacement_state_digest=replacement_state_digest,
            replacement_decision_count=(
                replacement_state.decision_count() if replacement_state is not None else 0
            ),
        )

    def _prepare(
        self,
        *,
        plan: ContextPackLayout,
        model: str,
    ) -> tuple[list[CacheSegment], list[str], str]:
        static_segments = self._build_static_segments(plan.static_blocks)
        trailing_parts = [
            block.content
            for block in [*plan.dynamic_blocks, *plan.history_blocks, *plan.result_blocks]
            if block.content
        ]
        adapter_name = "anthropic" if is_anthropic_model(model) else "flat"
        return static_segments, trailing_parts, adapter_name

    def _adapter_for_name(self, adapter_name: str) -> CachePackingAdapter:
        if adapter_name == "anthropic":
            return AnthropicCacheAdapter(min_cache_tokens=self._min_cache_tokens)
        return FlatStringCacheAdapter()

    def _build_static_segments(self, blocks: list[ContextBlock]) -> list[CacheSegment]:
        """每段独立成 ``CacheSegment``——不与相邻段合并。

        合并会把段边界从缓存边界上抹掉：断点只能落在合并后的巨段末尾，
        无法在段序的语义边界（如 data_safety 之后）打点。断点由
        ``cache_breakpoints`` 的累计 token 规则决定。
        """
        segments: list[CacheSegment] = []
        for block in blocks:
            if not block.content:
                continue
            segments.append(
                CacheSegment(
                    text=block.content,
                    cacheable=block.cacheable or block.zone == "static",
                    estimated_tokens=block.estimated_tokens,
                    sources=(block.source,),
                )
            )
        return segments


def is_anthropic_model(model: str) -> bool:
    lowered = model.lower()
    return any(lowered.startswith(prefix) for prefix in _ANTHROPIC_PREFIXES)
