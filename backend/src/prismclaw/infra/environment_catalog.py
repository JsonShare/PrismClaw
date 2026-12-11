"""外部环境的读侧快照：当前已加载的专家与技能目录。

专家/技能是否可用只取决于部署资产是否存在且通过加载；本模块不维护
额外的启停名单。每次 run 使用同一份 registry 快照构建作用域。
"""

from __future__ import annotations

from dataclasses import dataclass

from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry


@dataclass(frozen=True, slots=True)
class EnvironmentCatalogSnapshot:
    """一次 run 可见的外部环境。"""

    expert_registry: ExpertRegistry


class EnvironmentCatalog:
    """暴露当前已加载的专家目录。"""

    def __init__(self, *, expert_registry: ExpertRegistry) -> None:
        self._expert_registry = expert_registry

    def snapshot(self) -> EnvironmentCatalogSnapshot:
        return EnvironmentCatalogSnapshot(expert_registry=self._expert_registry)


__all__ = [
    "EnvironmentCatalog",
    "EnvironmentCatalogSnapshot",
]
