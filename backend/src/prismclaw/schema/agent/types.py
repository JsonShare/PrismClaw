from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from prismclaw.schema.agent.bundles import (
    ExpertLifecycleProtocol,
    ExtensionManagerProtocol,
    MCPManagerProtocol,
)
from prismclaw.schema.agent.task_runtime import ConfirmationDecision
from prismclaw.schema.agent.task_types import DeliveryContract, TaskSpec
from prismclaw.schema.llm.types import LLMClient
from prismclaw.schema.services.env_types import ExecutionEnv
from prismclaw.schema.services.experts import ExpertRegistryProtocol
from prismclaw.schema.storage.storage_types import SessionStore

if TYPE_CHECKING:
    from prismclaw.schema.content.content_types import RuntimeControlArtifact
    from prismclaw.schema.content.streaming import SubagentProgressBatch

# ── 并行任务运行时记录（原 engine/subagent/runtime/parallel.py 迁入） ──

CURRENT_PARALLEL_TASK_SCHEMA_VERSION: Literal["parallel_task.v3"] = "parallel_task.v3"

ParallelTaskKind = Literal["subagent", "fork"]
ParallelTaskStatus = Literal[
    "scheduled",
    "running",
    "completed",
    "failed",
    "cancelled",
]
PARALLEL_TASK_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})


class ParallelTaskRuntimeRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["parallel_task.v3"] = CURRENT_PARALLEL_TASK_SCHEMA_VERSION
    task_id: str
    # ``(agent_id, task_id)`` 组合唯一：同一 task 只属于一个 agent，
    # 但同一 agent 可以有多个 task（每次 Run 一个）。
    agent_id: str
    owner_session_id: str
    # 根会话当前执行轮 ID（ToolContext.request_id）。旧记录为 None，
    # 无法仅凭历史 task/run ID 反推时不归入“本轮”，避免跨轮混账。
    root_run_id: str | None = None
    source_call_id: str | None = None
    # 仅供 Lead 状态视图辨认派发目的；完整任务仍保留在 child 执行记录。
    task_goal_preview: str | None = None
    kind: ParallelTaskKind
    status: ParallelTaskStatus
    created_at_epoch_ms: int = Field(default_factory=lambda: int(time.time() * 1000))
    started_at_epoch_ms: int | None = None
    completed_at_epoch_ms: int | None = None
    result_summary: str | None = None
    error_summary: str | None = None
    run_id: str | None = None
    agent_name: str | None = None
    agent_source: str | None = None
    projection_payload: dict[str, Any] = Field(default_factory=dict)


# ── RunRequest (moved from core/agent/ownership.py) ────────────────


@dataclass
class RunRequest:
    """Agent 运行请求——从 ownership.py 提取到 contracts。

    delivery 层构造此对象，engine 层消费它。contracts 允许依赖 kernel。
    """

    session_id: str
    workspace_id: str
    agent_id: str
    user_message: str
    confirmation_decision: ConfirmationDecision | None = None
    sandbox_policy: Any = field(kw_only=True)
    model: str | None = None
    tool_context_extras: dict[str, Any] = field(default_factory=dict)
    attachments: list[Any] = field(default_factory=list)
    extra_system: str = ""
    user_id: str | None = None
    workspace_tag: Any = None
    user_profile: Any = None
    request_id: str | None = None
    task_id: str | None = None
    task_spec: TaskSpec | None = None
    recovery_run_id: str | None = None
    recovery_owner_worker_id: str | None = None
    recovery_reason: str | None = None
    # 用户指定技能（可多个，首轮前逐个激活）
    designated_skills: list[str] = field(default_factory=list)
    # 启动期解析的唯一审阅绑定；随 TaskSpec 持久化，恢复时不重读专家包。
    review_contract: DeliveryContract | None = None
    # run 内唯一完成状态（CompletionState）；由 loop 装配，Web 只读最终 review。
    completion_state: Any = None
    # §4.10 动态层：任务级技能路由结果（top-3 候选，仅提示不激活）。
    # 仅 TaskSpec 新建回合（非确认回合）由 _apply_fresh_governance_fields 写入；
    # RunRequest 是 run 级生命周期，确认回合/延续轮不触发路由，天然无残留。
    skill_route_hints: tuple[str, ...] = ()
    # RunPreparer 自动激活成功后写入，turn_preparation 首次消费后清空。
    auto_activation: RuntimeControlArtifact | None = field(
        default=None,
        repr=False,
        kw_only=True,
    )
    # 本 run 所属的 delivery 层会话标识（web channel = WS conversation_id）。
    # 引擎用它从 session_queue 桥 drain steering（排队消息提升注入）；
    # 非 web channel（CLI / 测试）不填 → steering 消费为 no-op；定时任务走 web channel。
    conversation_id: str | None = None
    # 本次 run 是否无人值守：没有人在场，也没有人会回答。
    # True 时① 摘除需要交互用户的工具（AskUserQuestion 等）——模型根本看不到
    # 提问入口，也就不会调用一个只会返回「等待回答」却不等人的工具；
    # ② 高风险任务的确认门降级为「按最优推荐先执行」，假设与待确认项写进正文。
    # 只由自动触发路径置位（定时任务、OpenAI 兼容 HTTP 端点），不进入客户端协议：
    # chat.send 恒为有人值守。
    unattended: bool = False
    # 用户显式引用的工作区文件（规范工作区根相对物理路径，不接受模型虚拟前缀）
    referenced_files: list[str] = field(default_factory=list)
    # 本轮右栏激活的 PrismDoc（§5.3）：preparer 据此注入结构摘要 ContextBlock。
    active_doc_id: str | None = None
    # V2 §7.1：客户端结算后的文稿版本断言；无断言字段的 headless 路径保持原行为。
    doc_head_revision: int | None = None
    doc_head_hash: str | None = None
    # 段落引用（§16）：只带 quoteId；正文由服务端按只读快照注入，不进 user_message。
    referenced_doc_quotes: list[str] = field(default_factory=list)
    # 落树/回放用的正文（原样，可含内联卡片标记）；user_message 是给模型的
    # 可读文本。None 表示两者相同（非 web 客户端不区分）。
    display_user_message: str | None = None
    # 客户端生成的消息标识：写入初始 user entry，供客户端把乐观气泡 re-key
    # 到服务端 entry（web channel 才有；CLI/恢复运行/steering 为 None）。
    client_message_id: str | None = None
    # 本轮发起用的用户 entry；恢复 run 从 TaskSpec 取回，供终态审查记录归属。
    source_user_entry_id: str = ""
    trajectory_audit_header: str | None = None
    approval_reason: str | None = None
    mfa_credential_id: str | None = None
    second_approver_id: str | None = None


# ── AgentDeps Protocol ─────────────────────────────────────────────


class ExpertDeps(Protocol):
    extension_manager: ExtensionManagerProtocol | None
    runtime_mcp_manager: MCPManagerProtocol | None
    lifecycle_manager: ExpertLifecycleProtocol | None
    expert_registry: ExpertRegistryProtocol | None


class AgentDeps(Protocol):
    """Agent 运行时需要的依赖契约。

    AgentRunnerDeps 是此 Protocol 的具体实现。
    delivery 层通过 AgentDeps 引用，不依赖 AgentRunnerDeps 的具体字段。

    解耦原理：delivery 层不再直接引用 AgentRunnerDeps 的字段名
    （callbacks / channel），
    而是通过 with_request_context() 的参数名注入请求级上下文。
    """

    @property
    def llm(self) -> LLMClient: ...

    @property
    def runtime_client(self) -> ExecutionEnv | None: ...

    @property
    def session_store(self) -> SessionStore | None: ...

    @property
    def expert(self) -> ExpertDeps: ...

    def with_request_context(
        self,
        *,
        progress_sink: Callable[[SubagentProgressBatch], Awaitable[None]] | None = None,
        terminal_sink: Callable[[ParallelTaskRuntimeRecord], Awaitable[None]] | None = None,
        channel: str | None = None,
    ) -> AgentDeps:
        """创建注入了请求级上下文的 deps 变体。

        delivery 层只调此方法，不知道 AgentRunnerDeps 的内部字段结构。
        具体的 dataclasses.replace 实现在 AgentRunnerDeps 中，delivery 看不到。
        """
        ...


__all__ = ["AgentDeps", "ExpertDeps", "RunRequest"]
