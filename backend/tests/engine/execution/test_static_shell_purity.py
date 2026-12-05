"""静态壳与复杂度解耦（SDD-ARCH-001 步 3a/3b / T1 / T2）。

锁 G1 / R1：静态壳是 ``(workspace 事实, model, 本轮可见集)`` 的纯函数，
复杂度不得影响能力索引与 bootstrap 的构建。历史上 simple 轮次会把
``<packages>`` / ``<skills>`` / ``<subagents>`` 置空并跳过 bootstrap
（D1 / D2），本测试锁定该分支不再回来。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest import mock

from prismclaw.engine.execution.capabilities.catalog import (
    AgentCatalogEntry,
    RuntimeCatalog,
    SkillCatalogEntry,
)
from prismclaw.engine.execution.query._static_context_types import StaticTurnShellCache
from prismclaw.engine.execution.query.context_preparation import StaticContextBuilder
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.schema.services.skills import SkillManifest

BOOTSTRAP_TEXT = "# 项目约定\n- 提交前跑 pytest\n"
_VISIBLE = {"read", "skill_search", "subagent_search", "sub_agent"}


class _Tool:
    def __init__(self, name: str) -> None:
        self.name = name
        self.description = f"{name} 描述"
        self.parameters = {"type": "object", "properties": {}}
        self.tool_class = "read"
        self.effect_class = "pure_read"
        self.expert_name = None


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    for name in sorted(_VISIBLE):
        registry.register(_Tool(name))
    return registry


def _skill_entry(name: str) -> SkillCatalogEntry:
    manifest = SkillManifest(
        name=name,
        description=f"desc of {name}",
        body=f"instructions for {name}",
        source="skill",
        file_path=f"/tmp/nonexistent-dir/{name}/SKILL.md",
    )
    return SkillCatalogEntry(
        name=name,
        description=f"desc of {name}",
        location="",
        instructions="",
        manifest=manifest,
    )


def _agent_entry(name: str) -> AgentCatalogEntry:
    return AgentCatalogEntry(
        name=name,
        description=f"{name} 子代理",
        manifest={"name": name, "tools": ["read"]},
    )


def _catalog() -> RuntimeCatalog:
    return RuntimeCatalog(tool_registry=_registry())


def _deps(*, bootstrap: str | None) -> SimpleNamespace:
    async def _get_bootstrap(_sid):
        return bootstrap

    budget = SimpleNamespace(
        compute_history_budget=lambda **kw: 8000,
        window_tokens=100_000,
        system_zone_tokens=8192,
        dynamic_zone_tokens=12288,
    )
    return SimpleNamespace(
        tools=_registry(),
        context_bootstrap_provider=SimpleNamespace(get_bootstrap=_get_bootstrap),
        static_shell_cache=StaticTurnShellCache(),
        expert=SimpleNamespace(lifecycle_manager=SimpleNamespace(generation=0)),
        config=SimpleNamespace(
            context=SimpleNamespace(
                budget=budget,
                compaction=SimpleNamespace(
                    history=SimpleNamespace(keep_recent_tokens=0),
                ),
            )
        ),
        ports=None,
        session_queue=object(),
    )


def _request():
    return SimpleNamespace(
        session_id="sess-1",
        workspace_id="ws-1",
        agent_id="agent-1",
    )


def _build(deps, *, visible=_VISIBLE):
    return asyncio.run(
        StaticContextBuilder().build(
            request=_request(),
            deps=deps,
            tree=None,
            tool_workspace_path="/tmp/ws",
            effective_model="test-model",
            skill_invocation=None,
            discovered_tools=None,
            subagent_depth=0,
            visible_tool_names=visible,
            session_scope=None,
        )
    )


def _patch_catalog():
    return (
        mock.patch.object(
            RuntimeCatalog,
            "list_skill_entries",
            return_value=[_skill_entry("code_review")],
        ),
        mock.patch.object(
            RuntimeCatalog,
            "list_agent_entries",
            return_value=[_agent_entry("executor")],
        ),
        mock.patch(
            "prismclaw.engine.execution.query.context_preparation._require_capability_catalog",
            lambda deps: _catalog(),
        ),
    )


def test_bootstrap_always_loaded() -> None:
    """T1（bootstrap 维度）：项目约定恒定进入静态壳（D2）。

    bootstrap（AGENTS.md 等项目约定）与 catalogs 同属 semi_stable，不按
    轮次筛选，故断言其无条件出现在壳内。
    """
    skills, agents, require = _patch_catalog()
    with skills, agents, require:
        deps = _deps(bootstrap=BOOTSTRAP_TEXT)
        built = _build(deps)

    assert BOOTSTRAP_TEXT.strip() in built.frozen_result.text
    # 目录内容断言：<skills>/<subagents> 段必须真的按 catalog 渲染，不能只是
    # 空壳标签——只查标签存在性会漏掉渲染器退化的情形。
    assert "<skills>" in built.frozen_result.text
    assert "`code_review`" in built.frozen_result.text
    assert "`executor`" in built.frozen_result.text


def test_shell_reused_for_same_facts() -> None:
    """T2：事实不变时同一会话连续两轮壳字节相同，且命中同一条缓存。"""
    skills, agents, require = _patch_catalog()
    with skills, agents, require:
        deps = _deps(bootstrap=BOOTSTRAP_TEXT)
        first = _build(deps)
        second = _build(deps)

    assert first.frozen_result.text == second.frozen_result.text
    assert len(deps.static_shell_cache.entries) == 1


def test_shell_rebuilt_when_visible_tools_change() -> None:
    """可见集是 ``<tools>`` 段的直接输入，变化后不得复用旧壳（D14）。

    ``<skills>`` / ``<subagents>`` 等段的存在与否由 ``inputs.tools`` 决定，
    因此收回 ``skill_search`` 必须改变壳字节，而不能命中旧条目。
    """
    visible_entries = mock.patch.object(
        RuntimeCatalog,
        "list_visible_tool_entries",
        side_effect=lambda **kw: [
            SimpleNamespace(llm_name=name, description=f"{name} 描述")
            for name in sorted(kw["visible_names"])
        ],
    )
    skills, agents, require = _patch_catalog()
    with visible_entries, skills, agents, require:
        deps = _deps(bootstrap=BOOTSTRAP_TEXT)
        with_skill_search = _build(deps, visible=_VISIBLE)
        without = _build(
            deps,
            visible=_VISIBLE - {"skill_search"},
        )

    assert "<skills>" in with_skill_search.frozen_result.text
    assert "<skills>" not in without.frozen_result.text
    assert with_skill_search.frozen_result.text != without.frozen_result.text
    assert len(deps.static_shell_cache.entries) == 2
