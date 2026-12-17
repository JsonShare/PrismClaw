"""专家包作用域门控：四个闸门 + allowed_tools 收敛 + 粘性/替换语义。

对应 docs/architecture/expert-scope-gate-sdd-v3.md §五 的门控断言与回归断言。
不变量：未激活专家包的一切能力都不可达；``session_scope is None`` 表示无作用域上下文，
不做任何限制（headless / 测试 / 装配未就绪）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from prismclaw.engine.execution.dispatch.execution_entry import (
    execute_preflighted_tool_calls,
)
from prismclaw.engine.experts.scope import UNRESTRICTED_SURFACE, Scope
from prismclaw.engine.hooks import HookDispatcher, HookEvent
from prismclaw.engine.hooks.handlers import HookHandler
from prismclaw.engine.hooks.schema import HookContext, HookResult
from prismclaw.engine.toolkit.registry.governance import (
    normalize_registry_tool_names,
    resolve_registry_tool_governance,
)
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.agent.capability import JsonValue
from prismclaw.schema.agent.data_types import TextBlock
from prismclaw.schema.content.content_types import ToolResult


def _ctx(scope: frozenset[str] | None) -> ToolContext:
    session_scope = (
        None
        if scope is None
        else Scope(
            kind="none",
            tool_surface=UNRESTRICTED_SURFACE,
            tool_owners=scope,
            member=False,
        )
    )
    return ToolContext(workspace_id="w", workspace_path=Path("/tmp"), session_scope=session_scope)


class _ExpertTool:
    """最小 Tool Protocol 实现；含 server_config 以便名字可带冒号。"""

    def __init__(self, name: str, owner: str | None) -> None:
        self.name = name
        self.expert_name = owner
        self.description = "d"
        self.parameters = {"type": "object", "properties": {}}
        self.side_effect = False
        self.is_concurrency_safe = True
        self.tool_class = "read"
        self.effect_class = "pure_read"
        if ":" in name:
            self.server_config = object()

    async def execute(self, args: dict[str, JsonValue], context: ToolContext) -> ToolResult:
        return ToolResult(tool_call_id="", content=[], is_error=False)


@pytest.fixture()
def registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(_ExpertTool("legal:search", "legal"))
    reg.register(_ExpertTool("fin:report", "fin"))
    reg.register(_ExpertTool("core_read", None))
    return reg


def _calls(*names: str) -> list[dict[str, JsonValue]]:
    return [
        {"id": str(i + 1), "function": {"name": n, "arguments": "{}"}} for i, n in enumerate(names)
    ]


def _run(
    registry: ToolRegistry,
    calls: list[dict[str, JsonValue]],
    scope: frozenset[str] | None,
) -> list[ToolResult]:
    return asyncio.run(execute_preflighted_tool_calls(registry, calls, _ctx(scope)))


# ── 闸门 ① 工具 ────────────────────────────────────────────────────────


def test_inactive_expert_tool_denied(registry: ToolRegistry) -> None:
    [res] = _run(registry, _calls("legal__search"), frozenset({"fin"}))
    assert res.is_error
    block = res.content[0]
    assert isinstance(block, TextBlock)
    assert "allowed_tool_owners_denied:legal" in block.text


def test_active_expert_tool_allowed(registry: ToolRegistry) -> None:
    [res] = _run(registry, _calls("legal__search"), frozenset({"legal"}))
    assert not res.is_error


def test_core_tool_always_allowed(registry: ToolRegistry) -> None:
    [res] = _run(registry, _calls("core_read"), frozenset())
    assert not res.is_error


def test_none_scope_disables_gating(registry: ToolRegistry) -> None:
    """None = 无专家包上下文，专家包工具也放行。"""
    [res] = _run(registry, _calls("legal__search"), None)
    assert not res.is_error


def test_mixed_batch_denies_only_out_of_scope(registry: ToolRegistry) -> None:
    legal, core = _run(registry, _calls("legal__search", "core_read"), frozenset())
    block = legal.content[0]
    assert isinstance(block, TextBlock)
    assert legal.is_error and "allowed_tool_owners_denied:legal" in block.text
    assert not core.is_error


# ── allowed_tools 越权收敛（R1）─────────────────────────────────────────


def test_allowed_tools_cannot_unlock_other_expert(registry: ToolRegistry) -> None:
    kept = normalize_registry_tool_names(
        registry, ["legal:search"], allowed_tool_owners=frozenset({"fin"})
    )
    assert kept == set()


def test_allowed_tools_keeps_in_scope(registry: ToolRegistry) -> None:
    kept = normalize_registry_tool_names(
        registry, ["legal:search"], allowed_tool_owners=frozenset({"legal"})
    )
    assert kept == {"legal:search"}


def test_allowed_tools_unfiltered_without_scope(registry: ToolRegistry) -> None:
    kept = normalize_registry_tool_names(registry, ["legal:search"], allowed_tool_owners=None)
    assert kept == {"legal:search"}


def test_governance_denies_out_of_scope_owner_tools(registry: ToolRegistry) -> None:
    resolved = resolve_registry_tool_governance(
        registry,
        skill_invocation=None,
        allowed_tool_owners=frozenset({"fin"}),
    )

    assert "fin:report" in resolved.visible_tools_for_llm
    assert "legal:search" not in resolved.visible_tools_for_llm
    assert "legal:search" not in resolved.callable_tools
    assert "legal:search" not in resolved.searchable_tools
    assert "core_read" in resolved.visible_tools_for_llm
    trace = [e for e in resolved.decision_trace if e.tool_name == "legal:search"]
    assert trace and trace[0].reducer == "ToolOwnerReducer"
    assert trace[0].reason == "tool_owner_not_in_session_scope"


# ── 闸门 ③ Hook ────────────────────────────────────────────────────────


class _Counter(HookHandler):
    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, context: HookContext) -> HookResult:
        self.calls += 1
        return HookResult.success()


def _dispatch(dispatcher: HookDispatcher, scope: frozenset[str] | set[str] | None) -> None:
    asyncio.run(dispatcher.dispatch(HookEvent.POST_TOOL, {}, active_experts=scope))


def test_inactive_expert_hook_skipped() -> None:
    d = HookDispatcher()
    expert_hook, core_hook = _Counter(), _Counter()
    d.register(HookEvent.POST_TOOL, expert_hook, expert_name="legal")
    d.register(HookEvent.POST_TOOL, core_hook)

    _dispatch(d, frozenset())
    assert expert_hook.calls == 0
    assert core_hook.calls == 1

    _dispatch(d, frozenset({"legal"}))
    assert expert_hook.calls == 1


def test_hook_runs_when_scope_is_none() -> None:
    d = HookDispatcher()
    hook = _Counter()
    d.register(HookEvent.POST_TOOL, hook, expert_name="legal")
    _dispatch(d, None)
    assert hook.calls == 1


# ── 闸门 ④ 子代理目录 ──────────────────────────────────────────────────
