"""ContextRuntimePorts — 依赖反转协议。

compression 层通过此协议访问 execution/hooks/security 能力，execution 层在
bootstrap 时注入实现。压缩层因此不 runtime import execution。

依赖方向（单向）：schema ← foundation/state ← compression.ports ← compression.*
← execution ← assembly/app。类型注解所需 execution 类型走 TYPE_CHECKING。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from pathlib import Path

    from prismclaw.engine.execution.checkpoint import RunSnapshot
    from prismclaw.engine.execution.output.output_compressor import CompressionStats
    from prismclaw.engine.hooks import CompactionContext
    from prismclaw.engine.security.gate.governance import ContextValidatorChain
    from prismclaw.schema.content.compaction import CompactResult
    from prismclaw.schema.content.content_types import ContentBlock, ToolResult
    from prismclaw.schema.session import SessionTree
    from prismclaw.schema.storage.persistence_types import RunSnapshotStore
    from prismclaw.schema.storage.storage_types import SessionStore


@dataclass(frozen=True, slots=True)
class HookInvocationResult:
    """invoke_compaction_hooks 的统一返回类型。

    把 experts.hooks.schema.HookOutcome 枚举收敛为字符串，避免
    compression 层 import experts 模块。
    """

    outcome: str  # "SUCCESS" | "BLOCKING"
    system_message: str | None = None


@runtime_checkable
class ContextRuntimePorts(Protocol):
    """compression 层访问 execution 能力的依赖反转协议。"""

    def get_effective_context_window(
        self,
        model_id: str | None,
        *,
        max_output_tokens_for_summary: int,
        fallback: int,
    ) -> int:
        """返回当前模型的有效上下文窗口大小。"""
        ...

    # ── execution.staging.tool_result_persistence ──
    def is_persisted_content(self, content: object) -> bool:
        """判断 content 是否为已持久化的工具结果引用（<persisted-output>）。"""
        ...

    def persist_tool_result_sync(
        self,
        *,
        tool_use_id: str,
        content: list[ContentBlock],
        reason: str,
        working_dir: str | Path | None,
        tool_name: str,
    ) -> str | None:
        """sync 版本的工具结果落盘；返回 <persisted-output> 引用文本。"""
        ...

    # ── execution.staging.context_block_persistence ──
    def persist_context_block(
        self,
        *,
        block_id: str,
        source: str,
        content: str,
        reason: str,
        working_dir: str | Path | None = None,
    ) -> str | None:
        """将 context block 落盘并返回引用文本。"""
        ...

    # ── execution.output.output_compressor ──
    def compress_tool_result(
        self,
        content: ToolResult,
        tool_name: str | None = None,
        tool_args: dict[str, object] | str | None = None,
    ) -> tuple[ToolResult, CompressionStats]:
        """压缩工具结果；返回 (compacted_result, stats)。"""
        ...

    # ── hooks (HookEvent + CompactionContext + HookOutcome) ──
    def build_compaction_context(
        self,
        *,
        session_id: str,
        workspace_id: str,
        agent_id: str,
        message_count: int,
        tokens_before: int,
    ) -> CompactionContext:
        """构造 hooks.CompactionContext 实例。"""
        ...

    async def notify_before_compaction(self, ctx: CompactionContext) -> None:
        """进程内 AgentHook 迭代：广播 before_compaction；registry 不可用时 no-op。

        与 invoke_compaction_hooks（专家包 dispatcher）是两条独立的 hook 通道。"""
        ...

    async def notify_after_compaction(self, ctx: CompactionContext, result: CompactResult) -> None:
        """进程内 AgentHook 迭代：广播 after_compaction；registry 不可用时 no-op。"""
        ...

    async def invoke_compaction_hooks(
        self,
        *,
        event: str,  # "PRE_COMPACT" | "POST_COMPACT"
        ctx: CompactionContext,
        payload: dict[str, Any] | None = None,
    ) -> HookInvocationResult | None:
        """触发 PRE_COMPACT / POST_COMPACT 事件。

        dispatcher 不可用时返回 None，调用方视为 SUCCESS 不阻断；
        PRE_COMPACT 返回 BLOCKING 时调用方中止压缩。"""
        ...

    # ── security.gate.governance ──
    def raise_circuit_breaker(self, *, message: str) -> None:
        """抛出 CircuitBreakerError。

        调用方先本地 breaker.is_open(threshold) 判定，再调此方法抛出。"""
        ...

    def get_context_validator_chain(self) -> ContextValidatorChain:
        """返回 ContextValidatorChain 实例，供 AssembleCoordinator 使用。"""
        ...

    # ── execution.checkpoint ──
    async def persist_run_snapshot(
        self,
        session_store: SessionStore,
        tree: SessionTree,
        snapshot: RunSnapshot,
        *,
        snapshot_store: RunSnapshotStore | None = None,
    ) -> None:
        """持久化 RunSnapshot（preservation.cleanup_on_terminal_exit 使用）。"""
        ...
