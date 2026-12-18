"""Expert subsystem contracts.

Protocols for expert loading, plus shared expert types.

契约数据形状（原 engine/experts/... 迁入，P3 schema→engine 归零）：
- ExpertPackage：原 engine/experts/loading/load_result.py
- ExpertLocalizedText / ExpertTeamInfo / ExpertMember / ExpertPackageManifest：
  原 engine/experts/manifest/expert_schema.py
- ExpertManifest：原 engine/experts/manifest/manifest.py
- is_valid_expert_name：原 engine/experts/registry/identity.py（纯名字格式谓词）
- ExpertRegistryProtocol：ExpertRegistry（engine 实现）的最小消费面
- ExpertError / ExpertErrorCode：原 engine/experts/codes.py（P4 批 2 迁入）
- SuggestCatalogEntry：原 engine/services/expert_suggest.py（P4 批 2 迁入）
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

# ── 专家包名格式（原 engine/experts/registry/identity.py 迁入） ──

_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,62}$")


def is_valid_expert_name(name: str) -> bool:
    """专家包名合法性（kebab-case）。"""
    return bool(_NAME_PATTERN.match(name))


class ExpertLoadProtocol(Protocol):
    """Protocol for expert loading — duck-typing compatible with LoadStrategy(ABC)."""

    def can_handle(self, install_path: Path) -> bool:
        """Check whether this strategy can handle the given install path."""
        ...

    async def load(
        self,
        expert_id: str,
        install_path: Path,
        *,
        data_base_dir: Path | None = None,
    ) -> tuple[Any | None, list[Any]]:
        """Load a expert, returning (loaded_expert | None, errors)."""
        ...


@dataclass(slots=True)
class ExpertReloadSummary:
    """Summary of a expert reload operation — zero prismclaw internal dependencies."""

    expert_count: int
    command_count: int
    agent_count: int
    generation: int


# ── 专家包 Manifest 数据形状（原 engine/experts/manifest/ 迁入） ──


class ExpertLocalizedText(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    en: str = Field(min_length=1)
    zh: str = Field(min_length=1)


class ExpertTeamInfo(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    lead_agent: str = Field(alias="leadAgent", min_length=1)
    member_agents: list[str] = Field(alias="memberAgents")


class ExpertMember(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, str_strip_whitespace=True)

    id: str = Field(min_length=1)
    display_name: ExpertLocalizedText = Field(
        alias="displayName",
        serialization_alias="displayName",
    )
    profession: ExpertLocalizedText
    avatar: str = Field(min_length=1)
    role: Literal["lead", "member"]


class ExpertPackageManifest(BaseModel):
    """02 §3.1 的专家清单；原始禁项在模型解析前单独检查。"""

    model_config = ConfigDict(extra="ignore", populate_by_name=True, str_strip_whitespace=True)

    name: str
    version: str
    description: str = Field(min_length=1)
    expert_type: Literal["agent", "team"] = Field(alias="expertType")
    agent_name: str = Field(alias="agentName", min_length=1)
    agents: list[str] | None = None
    skills: list[str] | None = None
    team_info: ExpertTeamInfo | None = Field(default=None, alias="teamInfo")
    members: list[ExpertMember] | None = None
    display_name: ExpertLocalizedText = Field(alias="displayName")
    profession: ExpertLocalizedText
    # 中文目标 40–50 字（仅告警）；接受中文字符串或 en/zh 映射两种表示。
    display_description: str | ExpertLocalizedText = Field(alias="displayDescription")
    avatar: str = Field(min_length=1)
    category_id: str = Field(alias="categoryId", min_length=1)
    category_name: str = Field(alias="categoryName", min_length=1)
    tags: list[str | ExpertLocalizedText] | None = None
    quick_prompts: list[ExpertLocalizedText] | None = Field(default=None, alias="quickPrompts")
    member_disabled_tools: list[str] = Field(
        default_factory=list,
        alias="memberDisabledTools",
    )


class ExpertManifest(BaseModel):
    """专家包 manifest 的不透明解析模型。

    字段是否存在由包级校验 ``validate_expert_package``（engine）决定；
    此处仅保留数据形状与名字格式的输入完整性校验。
    """

    name: str
    version: str | None = None
    description: str | None = None
    expert_type: Literal["agent", "team"] | None = Field(default=None, alias="expertType")
    agent_name: str | None = Field(default=None, alias="agentName")
    category_id: str | None = Field(default=None, alias="categoryId")
    category_name: str | None = Field(default=None, alias="categoryName")

    agents: str | list[str] | None = None
    skills: str | list[str] | None = None
    member_disabled_tools: list[str] = Field(
        default_factory=list,
        alias="memberDisabledTools",
    )

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    @model_validator(mode="after")
    def _validate(self) -> ExpertManifest:
        if not is_valid_expert_name(self.name):
            raise ValueError(f"Invalid expert name: {self.name!r}")
        return self


# ── 专家包加载产物（原 engine/experts/loading/load_result.py 迁入） ──


@dataclass(slots=True)
class ExpertPackage:
    """已加载专家包描述。

    直接持有结构化字段，ExtensionManager._build_expert_descriptor 直接读取构建 ExpertDescriptor。
    """

    name: str
    source: str
    path: str
    manifest: ExpertManifest | None = None
    # 结构化能力字段（声明式专家包加载产物）
    skills: list[Any] = field(default_factory=list)
    agents: list[Any] = field(default_factory=list)
    commands: list[Any] = field(default_factory=list)
    output_styles: dict[str, str] = field(default_factory=dict)
    root_path: Path | None = None
    # 平铺包名，来源为包目录名 / manifest.name。
    expert_name: str | None = None


# ── 专家注册表最小消费面 ──


class ExpertRegistryProtocol(Protocol):
    """ExpertRegistry（engine 实现）的最小消费面：查询已加载专家包。"""

    def get(self, expert_id: str) -> ExpertPackage | None:
        """按 ``expert.name`` 或 ``expert_id`` 命中专家包；未命中返回 None。"""
        ...

    def list_experts(self) -> tuple[ExpertPackage, ...]:
        """返回已加载专家包（保持构造时顺序）。"""
        ...


# ── 专家错误码（契约数据形状，原 engine/experts/codes.py 迁入） ──


class ExpertErrorCode(StrEnum):
    """专家与专家团重构的统一错误码（契约枚举全集，test_codes.py 冻结）。"""

    LEGACY_SUITE_UNSUPPORTED = "LEGACY_SUITE_UNSUPPORTED"
    EXPERT_UNAVAILABLE = "EXPERT_UNAVAILABLE"
    EXPERT_NOT_FOUND = "EXPERT_NOT_FOUND"
    EXPERT_ID_AMBIGUOUS = "EXPERT_ID_AMBIGUOUS"
    EXPERT_TOOL_SURFACE_EMPTY = "EXPERT_TOOL_SURFACE_EMPTY"
    EXPERT_PROMPT_TRUNCATED = "EXPERT_PROMPT_TRUNCATED"
    SKILL_SELECTION_LIMIT = "SKILL_SELECTION_LIMIT"
    EXTERNAL_SKILLS_CONFLICT = "EXTERNAL_SKILLS_CONFLICT"
    TEAM_REGISTRY_UNAVAILABLE = "TEAM_REGISTRY_UNAVAILABLE"
    MANIFEST_AGENT_TOOLS_FORBIDDEN = "MANIFEST_AGENT_TOOLS_FORBIDDEN"
    MANIFEST_AGENT_TOO_LONG = "MANIFEST_AGENT_TOO_LONG"
    MANIFEST_INVALID = "MANIFEST_INVALID"
    MANIFEST_EXPERT_HAS_HOOKS_OR_MCP = "MANIFEST_EXPERT_HAS_HOOKS_OR_MCP"


class ExpertError(Exception):
    """专家子系统统一异常。契约形状（原 engine/experts/codes.py 迁入）。"""

    def __init__(
        self,
        code: ExpertErrorCode,
        message: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail


# ── 输入期专家推荐目录条目（契约数据形状，原 engine/services/expert_suggest.py 迁入） ──


@dataclass(frozen=True, slots=True)
class SuggestCatalogEntry:
    """送入推荐 prompt 的专家目录条目（字段已本地化并截断）。"""

    id: str
    name: str
    category: str
    profession: str
    description: str
