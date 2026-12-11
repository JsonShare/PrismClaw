from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import TYPE_CHECKING, Any

from prismclaw.assembly.experts.expert_lifecycle import ExpertLifecycleManager
from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
from prismclaw.infra.environment_catalog import EnvironmentCatalog
from prismclaw.infra.settings import Settings
from prismclaw.infra.task_manager import TaskManager
from prismclaw.schema.shared import ProjectCapabilityLayout

if TYPE_CHECKING:
    from prismclaw.engine.mcp.client_manager import MCPClientManager


@dataclasses.dataclass(slots=True)
class ExpertRuntimeAssembly:
    expert_lifecycle_manager: ExpertLifecycleManager
    extension_manager: Any
    skill_provider: Any
    runtime_mcp_manager: Any
    expert_registry: ExpertRegistry
    environment_catalog: EnvironmentCatalog | None = None
    capability_layout: ProjectCapabilityLayout | None = None


async def build_expert_runtime(
    settings: Settings,
    *,
    workspace_default: Path | str,
    project_root: Path | str | None,
    task_manager: TaskManager | None,
    base_mcp_manager: MCPClientManager | None,
    capability_layout: ProjectCapabilityLayout | None = None,
) -> ExpertRuntimeAssembly:
    expert_lifecycle_manager = ExpertLifecycleManager(
        settings,
        workspace_default=workspace_default,
        project_root=project_root,
        additional_project_roots=[Path(workspace_default).expanduser()],  # noqa: ASYNC240
        task_manager=task_manager,
        base_mcp_manager=base_mcp_manager,
        capability_layout=capability_layout,
    )
    expert_runtime = await expert_lifecycle_manager.get_bundle()
    expert_registry = expert_runtime.expert_registry or ExpertRegistry(())
    environment_catalog = EnvironmentCatalog(expert_registry=expert_registry)
    return ExpertRuntimeAssembly(
        expert_lifecycle_manager=expert_lifecycle_manager,
        extension_manager=expert_runtime.extension_manager,
        skill_provider=expert_runtime.skill_provider,
        runtime_mcp_manager=expert_runtime.runtime_mcp_manager,
        expert_registry=expert_registry,
        environment_catalog=environment_catalog,
        capability_layout=expert_runtime.capability_layout,
    )
