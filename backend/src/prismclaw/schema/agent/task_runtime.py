from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# 跨模块共享的语义类型（保留命名契约）。仅单字段使用的 Literal 直接内联在
# 字段上，不再提升为全局别名——避免本模块膨胀成无消费者的"类型池"。
ConfirmationDecision = Literal["approve", "deny"]


class ProbeSignal(BaseModel):
    code: str
    # high 只用于恢复探针的阻塞级事实（工作区不可用/关键路径漂移）；
    # 预检探针的信号最高到 warning——触碰面不构成风险判级。
    severity: Literal["info", "warning", "high"]
    summary: str


class PreflightProbeResult(BaseModel):
    probe_id: str
    workspace_root: str | None = None
    mentioned_paths: list[str] = Field(default_factory=list)
    existing_paths: list[str] = Field(default_factory=list)
    critical_workspace_paths: list[str] = Field(default_factory=list)
    signals: list[ProbeSignal] = Field(default_factory=list)
    summary: str


class RecoveryProbeResult(BaseModel):
    probe_id: str
    workspace_root: str | None = None
    baseline_source: Literal["preflight_probe", "task_spec_text", "none"] = "none"
    status: Literal["ready", "degraded", "blocked"] = "ready"
    checked_paths: list[str] = Field(default_factory=list)
    missing_paths: list[str] = Field(default_factory=list)
    signals: list[ProbeSignal] = Field(default_factory=list)
    summary: str


class BackgroundJobState(BaseModel):
    """detached bash 的最小对账状态；进程句柄与 stderr 不进入快照。"""

    model_config = ConfigDict(frozen=True)

    job_id: str
    status: Literal["running", "completed", "failed", "timeout", "unknown"]
    kind: Literal["read", "write"] = "write"
    run_id: str = ""
    session_id: str = ""
    exit_code: int | None = None
    notified: bool = False
    stderr_tail: str = Field(default="", exclude=True)


class SourceAttempt(BaseModel):
    """一次可识别外部来源工具调用的机械结果；失败不生成来源收据。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # 既有 child envelope 共用一个有界 source 列表，用显式类型区分。
    record_type: Literal["attempt"] = "attempt"
    tool_name: str
    tool_call_id: str | None = None
    child_run_id: str | None = None
    child_session_id: str | None = None
    status: Literal["success", "denied", "error", "timeout", "no_hit"]
    attempted_at: str
    request_sha256: str | None = None
    # 仅结构化/标准化错误类别，不保存可能含敏感信息的远端错误正文。
    error_kind: str | None = None


class SourceEvidence(BaseModel):
    """一次成功外部来源响应的有界证明，不保存来源正文快照。

    哈希只绑定本次请求/响应，不证明语料真实性、检索相关性、法律效力
    或法律结论正确。``access_scope`` 描述实际返回的访问范围。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    record_type: Literal["evidence"] = "evidence"
    tool_name: str
    tool_call_id: str | None = None
    child_run_id: str | None = None
    child_session_id: str | None = None
    request_sha256: str | None = None
    response_sha256: str | None = None
    retrieved_at: str
    access_scope: Literal[
        "metadata_only",
        "search_result_rows",
        "citation_location_only",
        "provision_excerpt",
        "content_excerpt",
        "full_text",
        "unknown",
    ] = "unknown"
    locators: list[str] = Field(default_factory=list)
    truncated: bool = False
    # 检索范围本身不完整（如仅搜索 999 个 corpus 中的 1 个）。
    coverage_incomplete: bool = False
    caveats: list[str] = Field(default_factory=list)


class EvidenceRecord(BaseModel):
    """单流证据台账：一次工具调用的机械事实，或一条系统探针事实。"""

    evidence_id: str
    task_id: str
    tool_name: str
    status: Literal["ok", "error"]
    # 旧事件没有 run/session 归属时为空；当前 run 的评审不得复用这些记录。
    run_id: str = ""
    session_id: str = ""
    wrote_paths: list[str] = Field(default_factory=list)
    origin: Literal["main", "subagent", "system"] = "main"
    # 仅模板/提交工具填写；普通文件存在性检查不计算内容哈希。
    content_sha256: str | None = None
    verification: dict[str, object] | None = None
    source_evidence: list[SourceEvidence] = Field(default_factory=list)
    source_attempts: list[SourceAttempt] = Field(default_factory=list)
    # 仅 sub_agent 聚合的小摘要；不保存技能策略、完整 handoff 或正文。
    delivery_facts: dict[str, object] | None = None
    created_at_epoch_ms: int = Field(default_factory=lambda: int(time.time() * 1000))


class AcceptanceEvaluation(BaseModel):
    criterion: str
    status: Literal["met", "unmet", "unknown"]
    evidence_ids: list[str] = Field(default_factory=list)
    note: str | None = None


class DeliveryManifest(BaseModel):
    """Factual delivery projection for one root run; not a legal quality grade."""

    schema_version: Literal["1"] = "1"
    task_id: str
    run_id: str | None = None
    session_id: str | None = None
    # explicit_contract = TaskSpec/技能既有机械契约；member_handoff = 成员
    # 自报交付（只作事实投影，不自动升级为必需项）。
    requirement_source: Literal["explicit_contract", "member_handoff", "none"] = "none"
    outcome: Literal["complete_verified", "partial", "blocked", "needs_input", "open"]
    terminal_reason: str | None = None
    requested_items: list[dict[str, object]] = Field(default_factory=list)
    selected_members: list[dict[str, object]] = Field(default_factory=list)
    final_artifact_refs: list[dict[str, object]] = Field(default_factory=list)
    source_evidence_ids: list[str] = Field(default_factory=list)
    # 仅按机械状态计数；不把 no_hit/denied/timeout 解释为法律结论。
    source_attempt_counts: dict[str, int] = Field(default_factory=dict)
    open_questions: list[object] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    submission_counts: dict[str, int] = Field(default_factory=dict)
    generated_at_epoch_ms: int = Field(default_factory=lambda: int(time.time() * 1000))


class ReviewDecisionRecord(BaseModel):
    decision_id: str
    task_id: str
    source_user_entry_id: str = ""
    verdict: Literal["continue", "repair", "complete", "blocked", "terminated"]
    reason: str
    # 内核实际终态/码（如 budget_iterations、needs_user_input）；与机械评审
    # verdict 分开，避免提前 TERMINATE 被记录成 complete。
    terminal_reason: str | None = None
    decision_verdict: Literal["PROCEED", "RESTART", "REPAIR", "COMPLETE", "TERMINATE"] | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    acceptance_evaluation: list[AcceptanceEvaluation] = Field(default_factory=list)
    delivery_manifest: DeliveryManifest | None = None
    created_at_epoch_ms: int = Field(default_factory=lambda: int(time.time() * 1000))


class TaskMutation(BaseModel):
    mutation_id: str
    task_id: str
    expected_state_version: int
    actor_kind: Literal["loop", "recovery", "review", "system"]
    mutation_type: str
    patch: dict[str, object] = Field(default_factory=dict)
    evidence_ids: list[str] = Field(default_factory=list)
    caused_by_event_id: str | None = None
    created_at_epoch_ms: int = Field(default_factory=lambda: int(time.time() * 1000))


class TaskRuntimeState(BaseModel):
    task_id: str
    session_id: str
    workspace_id: str | None = None
    state: Literal[
        "awaiting_confirmation",
        "executing",
        "completed",
        "blocked",
    ]
    entry_resolution_status: Literal["ready", "failed"] = "ready"
    state_version: int = 1
    latest_review_decision_id: str | None = None
    pending_confirmation_reason: str | None = None
    checkpoint_cursor: str | None = None
    last_mutation_id: str | None = None
    created_at_epoch_ms: int = Field(default_factory=lambda: int(time.time() * 1000))
    updated_at_epoch_ms: int = Field(default_factory=lambda: int(time.time() * 1000))
