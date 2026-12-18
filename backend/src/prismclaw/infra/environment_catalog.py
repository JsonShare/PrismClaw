"""外部环境的读侧快照：当前已加载的专家与技能目录。

专家/技能是否可用只取决于部署资产是否存在且通过加载；本模块不维护
额外的启停名单。每次 run 使用同一份 registry 快照构建作用域。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


class ExpertRegistryProtocol(Protocol):
    """专家注册表的最小消费面：scope 构建只用 ``get`` / ``list_experts``。

    结构化满足 engine 的 ``ExpertRegistry``；infra 不 import engine。
    """

    def get(self, expert_id: str) -> Any:
        """按 ``expert.name`` 或 ``expert_id`` 命中专家包；未命中返回 None。"""
        ...

    def list_experts(self) -> tuple[Any, ...]:
        """返回已加载专家包（保持构造时顺序）。"""
        ...


@dataclass(frozen=True, slots=True)
class EnvironmentCatalogSnapshot:
    """一次 run 可见的外部环境。"""

    expert_registry: ExpertRegistryProtocol


class EnvironmentCatalog:
    """暴露当前已加载的专家目录。"""

    def __init__(self, *, expert_registry: ExpertRegistryProtocol) -> None:
        self._expert_registry = expert_registry

    def snapshot(self) -> EnvironmentCatalogSnapshot:
        return EnvironmentCatalogSnapshot(expert_registry=self._expert_registry)


__all__ = [
    "EnvironmentCatalog",
    "EnvironmentCatalogSnapshot",
    "ExpertRegistryProtocol",
]
