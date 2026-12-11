from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest

from prismclaw.assembly.experts.expert_lifecycle import ExpertLifecycleManager, ExpertRuntimeBundle
from prismclaw.assembly.workspace.runner_deps import build_workspace_scoped_runner_deps
from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
from prismclaw.engine.execution.loop.deps import AgentRunnerDeps, ExpertBundle
from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.infra.settings import Settings


async def test_workspace_bundle_owns_registry_and_environment_catalog(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_registry = ExpertRegistry([])
    workspace_registry = ExpertRegistry([])
    base_deps = AgentRunnerDeps(
        llm=cast(object, SimpleNamespace()),
        tools=ToolRegistry(),
        capability_catalog=RuntimeCatalog(),
        expert=ExpertBundle(
            lifecycle_manager=SimpleNamespace(_project_root=tmp_path),
            runtime_mcp_manager=None,
            environment_catalog=None,
            expert_registry=base_registry,
        ),
    )
    lifecycle = object.__new__(ExpertLifecycleManager)
    lifecycle._settings = cast(Settings, SimpleNamespace())
    bundle = ExpertRuntimeBundle(
        extension_manager=object(),
        skill_provider=object(),
        expert_registry=workspace_registry,
    )

    async def get_bundle() -> ExpertRuntimeBundle:
        return bundle

    monkeypatch.setattr(ExpertLifecycleManager, "__init__", lambda *args, **kwargs: None)
    monkeypatch.setattr(lifecycle, "get_bundle", get_bundle)
    monkeypatch.setattr(
        "prismclaw.assembly.workspace.runner_deps.ExpertLifecycleManager",
        lambda *args, **kwargs: lifecycle,
    )
    monkeypatch.setattr(
        "prismclaw.assembly.workspace.runner_deps.build_project_capability_layout",
        lambda **kwargs: SimpleNamespace(),
    )
    refresh = MagicMock()
    monkeypatch.setattr(
        "prismclaw.runtime.capability_refresh.refresh_runner_capabilities",
        refresh,
    )
    monkeypatch.setattr(
        "prismclaw.runtime.capability_refresh.schedule_mcp_capability_refresh",
        lambda *args, **kwargs: None,
    )
    settings = SimpleNamespace(
        skills=SimpleNamespace(
            workspace_skills_dir="skills",
            asset_skills_dir=str(tmp_path / "asset-skills"),
        ),
        experts=SimpleNamespace(asset_experts_dir="experts"),
        subagent=SimpleNamespace(asset_subagents_dir="agents"),
    )

    scoped = await build_workspace_scoped_runner_deps(
        cast(AgentRunnerDeps, base_deps),
        settings=cast(Settings, settings),
        workspace_root=tmp_path,
    )

    assert scoped.expert.expert_registry is workspace_registry
    assert scoped.expert.environment_catalog is not None
    assert scoped.expert.environment_catalog.snapshot().expert_registry is workspace_registry
    assert scoped.expert.environment_catalog.snapshot().expert_registry is not base_registry
    refresh.assert_called_once()
