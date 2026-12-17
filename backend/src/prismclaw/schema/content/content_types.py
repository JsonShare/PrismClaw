from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from prismclaw.schema.agent.data_types import ContentBlock as ContentBlock  # noqa: F401
from prismclaw.schema.agent.data_types import FileBlock as FileBlock  # noqa: F401
from prismclaw.schema.agent.data_types import ImageBlock as ImageBlock  # noqa: F401
from prismclaw.schema.agent.data_types import TextBlock as TextBlock  # noqa: F401
from prismclaw.schema.agent.task_types import DeliveryContract
from prismclaw.schema.content.subagent import (
    SubagentResultEnvelope as SubagentResultEnvelope,  # noqa: F401
)
from prismclaw.schema.services.skills import SkillIdentity


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class FileChangeEntry(BaseModel):
    model_config = ConfigDict(extra="allow")

    path: str
    name: str
    kind: str
    insertions: int = 0
    deletions: int = 0
    hunks: list[dict[str, Any]] = Field(default_factory=list)
    truncated: bool = False
    before_ref: str | None = None
    before_sha: str | None = None
    note: str | None = None


class UiArtifact(BaseModel):
    artifact_type: str
    file_changes: list[FileChangeEntry] = Field(default_factory=list)
    result_compaction_preview: dict[str, Any] | None = None


class PersistenceArtifact(BaseModel):
    artifact_type: str
    entry_type: str


class StateDeltaArtifact(BaseModel):
    delta_type: str
    tool_discoveries: list[dict[str, Any]] = Field(default_factory=list)


class ToolSkillInvocation(BaseModel):
    skill_name: str
    task_context: str
    args: dict[str, Any] = Field(default_factory=dict)
    source: Literal["model", "user", "system"] = "model"
    identity: SkillIdentity


class ToolSkillExecutionStrategy(BaseModel):
    skill_name: str
    execution_mode: Literal["inline", "fork", "subagent"] = "inline"
    allowed_tools: list[str] | None = None
    subagent_manifest: dict[str, Any] | None = None
    append_messages: list[dict[str, Any]] = Field(default_factory=list)
    summary: str = ""


class ToolContextModifier(BaseModel):
    active_skill_name: str
    allowed_tools_override: list[str] | None = None
    append_messages: list[dict[str, Any]] = Field(default_factory=list)
    clear_after_terminal_result: bool = True
    # 区分调用来源: "skill"(标准技能激活) 或 "command"(命令 dispatch)
    invocation_context: Literal["skill", "command"] = "skill"


class RuntimeControlArtifact(BaseModel):
    skill_name: str | None = None
    skill_summary: str | None = None
    skill_invocation: ToolSkillInvocation | None = None
    skill_execution_strategy: ToolSkillExecutionStrategy | None = None
    context_modifier: ToolContextModifier | None = None
    # 激活技能的审阅 profile；由 loop 原子绑定到当前 task。
    review_contract: DeliveryContract | None = None
    # present_files 声明的 workspace 根相对精确路径。
    declared_files: tuple[str, ...] = ()
    # 工具实际生成、仅供证据/恢复使用的产物路径；不追加 present_files 完成准则。
    evidence_files: tuple[str, ...] = ()
    # sub_agent 聚合后的真实成员/提交/缺口投影，供 root delivery manifest 使用。
    delivery_facts: dict[str, Any] | None = None


class SubagentResultItem(BaseModel):
    name: str
    agent_id: str | None = None
    run_id: str | None = None
    resumed_from_run_id: str | None = None
    child_session_id: str | None = None
    lifecycle: str | None = None
    status: str
    envelope: SubagentResultEnvelope | None = None
    # accepted / rejected / not_submitted / legacy_parsed / not_required /
    # not_configured。与 execution status 分开：timeout 下也可能保留部分内容。
    submission_status: str | None = None
    handoff_id: str | None = None
    submitted_at: str | None = None
    handoff_validation: dict[str, Any] | None = None
    artifact_validation: dict[str, Any] | None = None
    source_evidence: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None


class SubagentEnvelopeArtifact(BaseModel):
    execution_mode: str | None = None
    fork_status: str | None = None
    agent_name: str | None = None
    agent_source: str | None = None
    agent_id: str | None = None
    run_id: str | None = None
    resumed_from_run_id: str | None = None
    child_session_id: str | None = None
    lifecycle: str | None = None
    outcome: str | None = None
    submission_status: str | None = None
    submission_attempts: int | None = None
    handoff_id: str | None = None
    submitted_at: str | None = None
    turns: int | None = None
    tokens_input: int | None = None
    tokens_output: int | None = None
    duration_seconds: float | None = None
    model_used: str | None = None
    skill_origin: str | None = None
    preload_skills: list[str] = Field(default_factory=list)
    task_id: str | None = None
    final_text: str | None = None
    preservation_summary: dict[str, Any] | None = None
    result_envelope: SubagentResultEnvelope | None = None
    handoff_validation: dict[str, Any] | None = None
    artifact_validation: dict[str, Any] | None = None
    # 只含外部来源取回的有界证明，不复制条文/网页正文。
    source_evidence: list[dict[str, Any]] = Field(default_factory=list)
    results: list[SubagentResultItem] = Field(default_factory=list)


class ReferenceArtifact(BaseModel):
    artifact_type: str
    search_evidence: dict[str, Any] | None = None
    extract_result_count: int | None = None
    extract_source: str | None = None
    extract_cached: bool | None = None


class ToolResult(BaseModel):
    tool_call_id: str
    content: list[ContentBlock]
    is_error: bool = False
    # 失败归因（终止架构重构，2026-10-24）：区分"外部数据源/网络
    # 失败"（external）与"模型自身错误"（internal，如参数错、工具
    # 用错、本地执行异常）。None = 未打标，record 层按 internal 保守
    # 处理（保持旧行为，无回归）。消费方：call_handling 的签名窗口
    # 与连错计数按归因分流。
    error_origin: str | None = None
    ui_artifact: UiArtifact | None = None
    persistence_artifact: PersistenceArtifact | None = None
    state_delta: StateDeltaArtifact | None = None
    runtime_control: RuntimeControlArtifact | None = None
    subagent_envelope: SubagentEnvelopeArtifact | None = None
    reference_artifact: ReferenceArtifact | None = None
    metadata: dict[str, Any] | None = None
    # 当前进程内供证据提取使用；不属于用户可见结果，也不随工具结果
    # metadata/投影落库。需要长期保存的只是 SourceEvidence 的有界哈希。
    source_response: dict[str, Any] | None = Field(default=None, exclude=True, repr=False)
