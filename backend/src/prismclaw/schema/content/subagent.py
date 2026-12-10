from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field, field_validator


class EvidenceRef(BaseModel):
    """一条证据引用——从原始来源到陈述的可追溯链接。

    自动从 subagent 的 tool call 历史中提取，不依赖 LLM 手动填写。

    领域扩展通过 domain_extensions 存放，key 格式 ``{domain}.{field}``
    （如 ``my_domain.evidence_level``）。
    各域模块通过 EvidenceInferencer 注册表填充，核心不包含域逻辑。
    """

    source_type: str = ""  # "file" | "web" | "tool_output" | "reasoning"
    source_path: str = ""  # 文件路径 / URL / 工具调用 ID
    source_location: str = ""  # 行号 / 段落 / 锚点
    quoted_text: str = ""  # 原始证据的精确引用（防止改写失真）
    confidence: str = "high"  # "high" | "medium" | "low" | "unverified"

    # 领域扩展——由各域 EvidenceInferencer 自动填充
    # key 格式: "{domain}.{field}"，值均为字符串
    domain_extensions: dict[str, str] = Field(default_factory=dict)


class SubagentContextSnapshot(BaseModel):
    task_goal: str
    done_so_far: list[str] = Field(default_factory=list)
    key_findings: list[str] = Field(default_factory=list)
    prior_evidence: list[EvidenceRef] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    artifact_refs: list[str] = Field(default_factory=list)
    active_skill_name: str | None = None
    invoked_skill_names: list[str] = Field(default_factory=list)


class SubagentResultEnvelope(BaseModel):
    summary: str = ""
    # 团队阶段交接使用独立 JSON 对象。不能把整份 YAML/JSON 再转义成字符串
    # 塞进 summary：双层编码会显著增加模型引号转义错误，并丢失结构化字段。
    handoff: dict[str, Any] | None = None
    # 模型常把 findings/questions/actions 写成带 id/severity 的对象。核心不能
    # 因为这些附加结构不符合旧 list[str] 就丢弃整个 envelope/handoff；对象
    # 原样保留，由渲染和会话归并层做稳定文本化。
    findings: list[str | dict[str, Any]] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    decisions: list[str | dict[str, Any]] = Field(default_factory=list)
    open_questions: list[str | dict[str, Any]] = Field(default_factory=list)
    artifact_refs: list[str] = Field(default_factory=list)
    recommended_next_actions: list[str | dict[str, Any]] = Field(default_factory=list)
    confidence_assessment: str = ""  # "high" | "medium" | "low" 或结构化说明
    # 非致命解析/归一化警告；不代表团队 handoff schema 已通过。
    parse_warnings: list[str] = Field(default_factory=list)
    # 结果聚合阶段由运行时证实并补入的 handoff 字段；与解析失败严格区分。
    runtime_fills: list[str] = Field(default_factory=list)
    # accepted 父级投影可能有界化 task_goal/evidence quote；原始提交记录不变。
    projection: str | None = None
    # 提交工具显式提供的 partial/blocked 原因；与模型正文分开保留。
    partial_reason: str | None = None

    @field_validator("confidence_assessment", mode="before")
    @classmethod
    def _structured_confidence_to_text(cls, value: object) -> object:
        """Keep object-form confidence without rejecting the whole envelope.

        Models commonly return ``{"overall_confidence": ..., "rationale": ...}``
        even when the schema declares a string. Rejecting that payload would
        discard an otherwise valid summary/handoff and dump raw JSON to the
        parent. Preserve the object as readable JSON text instead.
        """
        if value is None or isinstance(value, str):
            return value
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, sort_keys=True)
        return value
