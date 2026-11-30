"""技能上下文修饰通道契约测试（t8 复核补盲）。

锁定 `_apply_context_modifiers_from_results` 的行为契约——本通道是
execute_tools 闭包中 `state.pending_meta_messages` 的消费/写回对象
（Phase 3 由 `meta_messages_override` 更名保留，SDD 偏差 1）。

语义（改名前后一致，此测试锁定防回归）：
- messages_override 是累积容器：返回值在其尾部追加技能切换提示与
  modifier.append_messages（调用方全量替换 state.pending_meta_messages）
- 技能实际变化（激活/切换）时记录 context injection；同技能重复
  断言不产生新 injection
- resolved invocation state 来自 modifier，并经
  project_active_skill_invocation 投影
"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
from prismclaw.engine.execution.capabilities.view import derive_skill_view
from prismclaw.engine.execution.checkpoint.persistence import RunSnapshot
from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
from prismclaw.engine.execution.skills.skill_dispatch import (
    ContextInjection,
    _apply_context_modifiers_from_results,
)
from prismclaw.engine.experts.scope import Scope
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.infra.config.capability_policy import CapabilityPolicySnapshot
from prismclaw.schema.agent.session import ProjectionInputMessage
from prismclaw.schema.agent.types import RunRequest
from prismclaw.schema.content.content_types import (
    RuntimeControlArtifact,
    ToolContextModifier,
    ToolResult,
)
from prismclaw.schema.services.skills import SkillInvocationState, SkillManifest


def _entry(name: str, owner: str | None = None) -> SkillCatalogEntry:
    return SkillCatalogEntry(
        name=name,
        description=name,
        location=f"/{owner or 'base'}/{name}/SKILL.md",
        instructions=f"instr-{owner or 'base'}-{name}",
        manifest=SkillManifest(name=name, body=f"BODY {owner or 'base'} {name}"),
        expert_name=owner,
    )


def _make_deps(entries: tuple[SkillCatalogEntry, ...]) -> SimpleNamespace:
    return SimpleNamespace(
        capability_catalog=RuntimeCatalog(skill_entries=entries),
        tools=None,  # allowed_tools_override=None → 不触达 registry
    )


def _make_result(active_skill_name: str, append_text: str | None = None) -> ToolResult:
    modifier = ToolContextModifier(
        active_skill_name=active_skill_name,
        allowed_tools_override=None,
        clear_after_terminal_result=False,
        invocation_context="skill",
        append_messages=([{"role": "user", "content": append_text}] if append_text else []),
    )
    return ToolResult.model_construct(
        tool_call_id="",
        content=[],
        is_error=False,
        runtime_control=RuntimeControlArtifact(
            skill_name=active_skill_name,
            skill_execution_strategy=None,
            context_modifier=modifier,
        ),
    )


def _run(
    messages_override: list[ProjectionInputMessage] | None,
    skill_invocation: SkillInvocationState | None,
    results: list[ToolResult],
    *,
    entries: tuple[SkillCatalogEntry, ...] = (),
    owners: frozenset[str] = frozenset(),
    snapshot: SimpleNamespace | None = None,
) -> tuple[
    SkillInvocationState | None,
    list[ProjectionInputMessage] | None,
    list[ContextInjection],
]:
    if snapshot is None:
        snapshot = SimpleNamespace(
            invoked_skill_state=SimpleNamespace(skills={}, active_invocation=None),
        )
    view = derive_skill_view(
        Scope(kind="none", tool_owners=owners),
        entries,
        policy=CapabilityPolicySnapshot(version=1, states={}),
    )
    tool_ctx = SimpleNamespace(skill_view=lambda: view)
    # project_active_skill_invocation 的落盘投影与业务无关，短路之
    with patch(
        "prismclaw.engine.compression.preservation.project_preservation_runtime",
        lambda **kwargs: None,
    ):
        return _apply_context_modifiers_from_results(
            deps=cast(AgentRunnerDeps, _make_deps(entries)),
            request=cast(RunRequest, SimpleNamespace(agent_id="agent-test")),
            snapshot=cast(RunSnapshot, snapshot),
            tool_ctx=cast(ToolContext, tool_ctx),
            results=results,
            skill_invocation=skill_invocation,
            messages_override=messages_override,
        )


def test_skill_switch_appends_switch_and_activation_messages() -> None:
    prior: list[ProjectionInputMessage] = [
        {"role": "user", "content": "earlier-injection"}
    ]
    invocation = SkillInvocationState.model_construct(
        skill_name="skill_a",
        is_active=True,
    )
    resolved, updated, injections = _run(
        prior,
        invocation,
        [_make_result("skill_b", append_text="skill-b 激活注入")],
    )

    # 累积语义：返回值 = 既有队列 + 切换提示 + 激活注入
    assert updated is not None
    assert resolved is not None
    assert updated is not prior
    assert updated[0] == prior[0]
    switch_message = updated[1]
    activation_message = updated[2]
    assert isinstance(switch_message, dict)
    assert isinstance(activation_message, dict)
    assert "从技能“skill_a”切换到技能“skill_b”" in switch_message["content"]
    assert activation_message["content"] == "skill-b 激活注入"
    # 状态演化：解析结果跟随 modifier
    assert resolved.skill_name == "skill_b"
    # 技能变化 → 记一条 context injection
    assert len(injections) == 1
    assert injections[0].skill_name == "skill_b"
    assert injections[0].content == "skill-b 激活注入"


def test_same_skill_reassert_appends_but_no_new_injection() -> None:
    invocation = SkillInvocationState.model_construct(
        skill_name="skill_b",
        is_active=True,
    )
    _, updated, injections = _run(
        None,
        invocation,
        [_make_result("skill_b", append_text="重复断言")],
    )
    # 同技能重复断言：不产生切换提示、不产生新 injection
    assert updated is not None
    assert len(updated) == 1
    message = updated[0]
    assert isinstance(message, dict)
    assert message["content"] == "重复断言"
    assert injections == []


def test_messages_override_none_starts_fresh_queue() -> None:
    resolved, updated, injections = _run(
        None,
        None,
        [_make_result("skill_c", append_text="首次激活")],
    )
    assert updated is not None
    assert resolved is not None
    message = updated[0]
    assert isinstance(message, dict)
    assert message["content"] == "首次激活"
    assert resolved.skill_name == "skill_c"
    assert len(injections) == 1


def test_record_and_context_projection_use_the_entry_selected_by_view() -> None:
    invocation = SkillInvocationState.model_construct(
        skill_name="workflow",
        expert_name="writer",
        is_active=True,
    )
    base = _entry("shared")
    package = _entry("shared", "writer")
    snapshot = SimpleNamespace(
        invoked_skill_state=SimpleNamespace(skills={}, active_invocation=None),
    )

    resolved, _, _ = _run(
        None,
        invocation,
        [_make_result("shared")],
        entries=(package, base),
        owners=frozenset({"writer"}),
        snapshot=snapshot,
    )

    assert resolved is not None
    assert resolved.expert_name is None
    record = snapshot.invoked_skill_state.skills["shared"]
    assert record.skill_path == base.location
    assert record.content_digest == hashlib.sha1(base.instructions.encode("utf-8")).hexdigest()[:16]
