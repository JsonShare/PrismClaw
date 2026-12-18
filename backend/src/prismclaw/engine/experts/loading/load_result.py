"""专家包加载结果与结构化错误。

ExpertPackage 数据形状已迁至 prismclaw.schema.services.experts。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from prismclaw.schema.services.experts import ExpertPackage

if TYPE_CHECKING:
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
class PackageLoadResult:
    """成功加载的专家包、加载错误与全局技能汇总。"""

    enabled: list[ExpertPackage] = field(default_factory=list)
    errors: list[PackageError] = field(default_factory=list)
    global_skills: list[SkillManifest] = field(default_factory=list)

    @property
    def all_experts(self) -> list[ExpertPackage]:
        return self.enabled
