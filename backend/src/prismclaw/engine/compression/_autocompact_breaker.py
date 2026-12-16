from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from prismclaw.engine.foundation.metrics import emit

if TYPE_CHECKING:
    # 仅类型注解所需，runtime 不依赖 execution。
    from prismclaw.engine.execution.checkpoint import CompressionRuntimeState


# Circuit Breaker


@dataclass
class AutocompactBreaker:
    """Autocompact 熔断 + 溢出续跑许可。

    两个计数器语义不同，**不得合并**（SDD §5.4.2）：

    - ``consecutive_failures``：连续失败熔断计数。达到阈值后不再尝试压缩，
      成功一次即归零。它管的是「压缩本身在反复失败」。
    - ``overflow_retries``：溢出事件的一次性续跑许可，整会话上限
      ``MAX_OVERFLOW_RETRY``。它管的是「这次溢出还允许再发一次请求吗」，
      与压缩成功与否无关，因此 ``reset()`` 不清它。

    状态刻意保持简单——每 session 一份，生命周期由 runner 持有，跨 turn 保留。
    """

    consecutive_failures: int = 0
    overflow_retries: int = 0

    def get_consecutive_failures(self) -> int:
        return int(self.consecutive_failures)

    def increment(self) -> int:
        self.consecutive_failures += 1
        return self.consecutive_failures

    def reset(self) -> None:
        """压缩成功：清连续失败。续跑许可不清（它是会话级配额）。"""
        self.consecutive_failures = 0

    def is_open(self, threshold: int) -> bool:
        return self.consecutive_failures >= max(1, int(threshold))

    def try_acquire_overflow_retry(self, limit: int) -> bool:
        """占用一次溢出续跑许可；已用满返回 False（调用方必须停止续跑）。"""
        if self.overflow_retries >= max(1, int(limit)):
            return False
        self.overflow_retries += 1
        return True

    def to_dict(self) -> dict[str, int]:
        return {
            "consecutive_failures": self.consecutive_failures,
            "overflow_retries": self.overflow_retries,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> AutocompactBreaker:
        if not isinstance(data, dict):
            return cls()
        # 旧持久化快照没有 overflow_retries：明确定义的空值 = 尚未占用续跑许可。
        return cls(
            consecutive_failures=int(data.get("consecutive_failures", 0) or 0),
            overflow_retries=int(data.get("overflow_retries", 0) or 0),
        )


def _resolve_breaker(
    compression_runtime: CompressionRuntimeState,
) -> AutocompactBreaker:
    """从持久化运行时状态重建熔断器。

    ``CompressionRuntimeState`` 是熔断计数的唯一所有者（随 run snapshot 落盘，
    跨 reload / resume / replay 保留）；``AutocompactBreaker`` 只是它在一次压缩
    流程内的可变投影——每次变更后立刻 ``_persist_breaker_state`` 回写，所以这里
    每次重建即可，不需要缓存。

    曾经这里把新实例挂到 ``deps.autocompact_breaker`` 当缓存。``deps`` 是长期
    容器（应用级 ``web_deps.runner_deps``，或按 user+workspace 缓存的那一份，
    每个 run 都不复制），挂上去之后被**该作用域下所有会话共享**：A 会话连续
    失败 3 次，B 会话的压缩就会被判熔断。缓存省下的只是两次 int 读取，代价是
    跨会话串状态——已删除挂载。
    """
    return AutocompactBreaker(
        consecutive_failures=compression_runtime.consecutive_failures,
        overflow_retries=compression_runtime.overflow_retries,
    )


def _persist_breaker_state(
    compression_runtime: CompressionRuntimeState,
    breaker: AutocompactBreaker,
) -> None:
    """Flush the breaker counter to ``CompressionRuntimeState``.

    Best-effort: any failure to write back is swallowed so a
    transient persistence error does not break the compaction
    flow.
    """
    with contextlib.suppress(Exception):
        compression_runtime.consecutive_failures = breaker.get_consecutive_failures()
        compression_runtime.overflow_retries = breaker.overflow_retries


def _persist_summary_text(
    compression_runtime: CompressionRuntimeState,
    text: str,
) -> None:
    """Flush the last successful summary text to ``CompressionRuntimeState``.

    The session-memory bypass in ``try_compaction`` can reuse this
    persisted text to re-anchor a reloaded session without calling
    the LLM again.
    """
    with contextlib.suppress(Exception):
        compression_runtime.last_successful_summary_text = (text or "")[:16_000]


_METRIC_AUTOCOMPACT_TRIGGER = "autocompact.trigger"
_METRIC_AUTOCOMPACT_SUCCESS = "autocompact.summary_success"
_METRIC_AUTOCOMPACT_FAILURE = "autocompact.summary_failure"
_METRIC_AUTOCOMPACT_GAUGE = "autocompact.consecutive_failures"
_METRIC_AUTOCOMPACT_OPEN = "autocompact.circuit_breaker_open"

_PROMPT_TOO_LONG_REASON = "prompt_too_long"


def _emit_breaker_metric(
    name: str,
    *,
    error_type: str | None = None,
    breaker: AutocompactBreaker,
) -> None:
    try:
        if name == _METRIC_AUTOCOMPACT_GAUGE:
            emit(
                name,
                float(breaker.get_consecutive_failures()),
                kind="gauge",
            )
        elif error_type is not None:
            emit(name, 1.0, kind="counter", labels={"error_type": error_type})
        else:
            emit(name, 1.0, kind="counter")
    except Exception:
        # Metrics are observability-only; never block the run path.
        return
