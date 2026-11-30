"""专家包加载结果与结构化错误。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from prismclaw.engine.experts.manifest import ExpertManifest
    from prismclaw.schema.services.skills import SkillManifest


@dataclass(slots=True)
class PackageError:
    """结构化专家包错误；具体子类固定 ``type`` 并提供上下文化消息。"""

    type: str = ""
    source: str = ""
    expert: str | None = None
    message: str | None = None

    def format_message(self) -> str:
        if self.message:
            return self.message
        expert_part = f"[{self.expert}] " if self.expert else ""
        return f"{expert_part}{self.type} (source={self.source})"


@dataclass(slots=True)
class ExpertPackage:
    """已加载专家包描述。

    直接持有结构化字段，ExtensionManager._build_expert_descriptor 直接读取构建 ExpertDescriptor。
    """

    name: str
    source: str
    path: str
    enabled: bool = True
    version: str | None = None
    manifest: ExpertManifest | None = None
    # 结构化能力字段（声明式专家包加载产物）
    skills: list[Any] = field(default_factory=list)
    agents: list[Any] = field(default_factory=list)
    commands: list[Any] = field(default_factory=list)
    output_styles: dict[str, str] = field(default_factory=dict)
    root_path: Path | None = None
    # 平铺包名，来源为包目录名 / manifest.name。
    expert_name: str | None = None

    @property
    def expert_id(self) -> str:
        return f"{self.name}@{self.source}"


@dataclass(slots=True)
class PackageLoadResult:
    """三段式加载结果。"""

    enabled: list[ExpertPackage] = field(default_factory=list)
    disabled: list[ExpertPackage] = field(default_factory=list)
    errors: list[PackageError] = field(default_factory=list)
    global_skills: list[SkillManifest] = field(default_factory=list)

    @property
    def all_experts(self) -> list[ExpertPackage]:
        return [*self.enabled, *self.disabled]
