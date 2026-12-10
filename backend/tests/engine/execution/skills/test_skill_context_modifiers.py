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
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
from prismclaw.engine.execution.capabilities.view import derive_skill_view
from prismclaw.engine.execution.checkpoint.models import InvokedSkillRecord, InvokedSkillState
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
    ToolSkillInvocation,
)
from prismclaw.schema.services.skills import SkillIdentity, SkillInvocationState, SkillManifest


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
            skill_invocation=ToolSkillInvocation(
                skill_name=active_skill_name,
                task_context="test",
                source="model",
                identity=SkillIdentity(name=active_skill_name),
            ),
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
        snapshot = SimpleNamespace(invoked_skill_state=InvokedSkillState())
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
    invocation = SkillInvocationState(
        skill_name="skill_a",
        identities=[SkillIdentity(name="skill_a")],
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
    invocation = SkillInvocationState(
        skill_name="skill_b",
        identities=[SkillIdentity(name="skill_b")],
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


def test_subagent_reads_current_active_invocation_and_records() -> None:
    from prismclaw.engine.subagent.core._result_types import _coerce_skill_invocation
    from prismclaw.engine.subagent.core.contract import (
        _active_skill_name,
        _invoked_skill_names,
    )
    from prismclaw.engine.toolkit.registry.discovery import _coerce_skill_invocation as discover

    identity = SkillIdentity(name="shared", expert_name="alpha", origin="expert")
    active = SkillInvocationState(
        skill_name="shared", identities=[identity], is_active=True
    )
    record = InvokedSkillRecord(identity=identity)
    state = InvokedSkillState(active_invocation=active, records=[record]).model_dump(
        mode="json"
    )
    ctx = SimpleNamespace(invoked_skill_state=state)

    assert _coerce_skill_invocation(state) == active
    assert discover(cast(ToolContext, ctx)) == active
    assert _active_skill_name(cast(ToolContext, ctx)) == "shared"
    assert _invoked_skill_names(cast(ToolContext, ctx)) == ["shared"]


def test_audit_records_keep_same_name_owners_distinct() -> None:
    alpha = _entry("shared", "alpha")
    beta = _entry("shared", "beta")
    snapshot = SimpleNamespace(
        invoked_skill_state=SimpleNamespace(records=[], active_invocation=None),
    )

    for entry in (alpha, beta, alpha):
        result = _make_result("shared")
        result.runtime_control.skill_invocation = ToolSkillInvocation(
            skill_name="shared",
            task_context="test",
            source="model",
            identity=SkillIdentity.from_entry(entry),
        )
        _run(
            None,
            None,
            [result],
            entries=(alpha, beta),
            owners=frozenset({"alpha", "beta"}),
            snapshot=snapshot,
        )

    records = snapshot.invoked_skill_state.records
    assert [record.identity.expert_name for record in records] == ["alpha", "beta"]
    assert all(record.identity.origin is None for record in records)


def test_same_name_owner_switch_has_distinct_label_and_injection() -> None:
    alpha = _entry("shared", "alpha")
    beta = _entry("shared", "beta")
    prior = SkillInvocationState(
        skill_name="shared",
        identities=[SkillIdentity.from_entry(alpha)],
        is_active=True,
    )

    result = _make_result("shared", append_text="BETA BODY")
    assert result.runtime_control.skill_invocation is not None
    result.runtime_control.skill_invocation.identity = SkillIdentity.from_entry(beta)
    resolved, updated, injections = _run(
        None,
        prior,
        [result],
        entries=(alpha, beta),
        owners=frozenset({"alpha", "beta"}),
    )

    assert resolved is not None
    assert [item.expert_name for item in resolved.identities] == ["beta"]
    assert updated is not None
    switch_message = next(
        message
        for message in updated
        if isinstance(message, dict) and "切换到技能" in str(message.get("content"))
    )
    assert "alpha:shared" in switch_message["content"]
    assert "beta:shared" in switch_message["content"]
    assert len(injections) == 1
    assert injections[0].skill_name == "beta:shared"
    assert injections[0].entry_id.startswith("skill_beta:shared_")


def test_record_and_context_projection_use_the_entry_selected_by_view() -> None:
    invocation = SkillInvocationState(
        skill_name="workflow",
        identities=[SkillIdentity(name="workflow", expert_name="writer")],
        is_active=True,
    )
    base = _entry("shared")
    package = _entry("shared", "writer")
    snapshot = SimpleNamespace(invoked_skill_state=InvokedSkillState())

    resolved, _, _ = _run(
        None,
        invocation,
        [_make_result("shared")],
        entries=(package, base),
        owners=frozenset({"writer"}),
        snapshot=snapshot,
    )

    assert resolved is not None
    assert [identity.expert_name for identity in resolved.identities] == [None]
    record = snapshot.invoked_skill_state.records[0]
    assert record.identity.name == "shared"
    assert record.identity.expert_name is None
    assert record.skill_path == base.location
    expected_digest = (
        hashlib.sha1(record.rendered_prompt_fragment.encode("utf-8")).hexdigest()[:16]
        if record.rendered_prompt_fragment
        else ""
    )
    assert record.content_digest == expected_digest


def test_failed_dispatch_does_not_record_or_apply_activation() -> None:
    entry = _entry("workflow", "writer")
    result = _make_result("workflow", append_text="FORK BODY")
    result.is_error = True
    snapshot = SimpleNamespace(
        invoked_skill_state=InvokedSkillState(),
    )

    resolved, _, injections = _run(
        None,
        None,
        [result],
        entries=(entry,),
        owners=frozenset({"writer"}),
        snapshot=snapshot,
    )

    assert resolved is None
    assert injections == []
    assert snapshot.invoked_skill_state.records == []


def test_fork_dispatch_uses_agents_envelope_and_carries_skill_policy() -> None:
    import asyncio

    from prismclaw.engine.execution.skills.skill_dispatch import (
        _dispatch_skill_execution_strategy_result,
    )
    from prismclaw.schema.content.content_types import ToolSkillExecutionStrategy

    captured: dict[str, object] = {}

    class _Registry:
        def register(self, _name, _manifest) -> None:
            return None

    class _Subagent:
        registry = _Registry()

        async def execute(self, args, _ctx, **kwargs):
            captured.update(args)
            captured["skill_invocation"] = kwargs.get("skill_invocation")
            return ToolResult(tool_call_id="call", content=[])

    subagent = _Subagent()

    class _Tools:
        def get(self, name: str):
            if name == "sub_agent":
                return subagent
            return SimpleNamespace(name=name) if name == "read" else None

        def names(self) -> list[str]:
            return ["read", "sub_agent"]

    result = _make_result("workflow")
    assert result.runtime_control.skill_invocation is not None
    plan = ToolSkillExecutionStrategy(
        skill_name="workflow",
        execution_mode="fork",
        allowed_tools=["read"],
        subagent_manifest={
            "name": "workflow-agent",
            "description": "test",
            "system_prompt": "do work",
        },
    )
    deps = SimpleNamespace(tools=_Tools(), capability_catalog=None)

    dispatched_result = asyncio.run(
        _dispatch_skill_execution_strategy_result(
            deps=cast(AgentRunnerDeps, deps),
            tool_ctx=cast(
                ToolContext,
                SimpleNamespace(
                    session_scope=Scope(
                        kind="none",
                        tool_owners=frozenset(),
                    )
                ),
            ),
            result=result,
            plan=plan,
            runtime_control=result.runtime_control,
        )
    )

    assert not dispatched_result.is_error
    agents = captured["agents"]
    assert isinstance(agents, list) and len(agents) == 1
    assert agents[0]["agent_name"] == "workflow-agent"
    assert "_skill_invocation" not in agents[0]
    state = captured["skill_invocation"]
    assert state["allowed_tools_override"] == ["read"]
    assert state["identities"][0]["name"] == "workflow"


def test_fork_dispatch_registers_manifest_for_real_subagent_tool() -> None:
    import asyncio

    from prismclaw.engine.execution.skills.skill_dispatch import (
        _dispatch_skill_execution_strategy_result,
    )
    from prismclaw.engine.security.gate.types import ParallelTaskExtras, TaskRuntimeContext
    from prismclaw.engine.subagent.tool import SubAgentTool
    from prismclaw.schema.config.config import SubAgentConfig
    from prismclaw.schema.content.content_types import ToolSkillExecutionStrategy

    seen_contexts: list[object] = []

    class _Executor:
        async def run(self, manifest, task, child_context, **kwargs):
            from prismclaw.engine.subagent.core._result_types import AgentRunResult

            seen_contexts.append(child_context)
            return AgentRunResult(
                tool_result=ToolResult(tool_call_id="call", content=[]),
                outcome="success",
                turns=1,
                tokens_input=0,
                tokens_output=0,
                duration_seconds=0.0,
                model_used="test",
            )

    catalog = RuntimeCatalog()
    tool = SubAgentTool(
        executor=_Executor(),  # type: ignore[arg-type]
        registry=SimpleNamespace(register=lambda *_args: None),
        settings=SubAgentConfig(),
        capability_catalog=catalog,
    )
    result = _make_result("workflow")
    plan = ToolSkillExecutionStrategy(
        skill_name="workflow",
        execution_mode="fork",
        allowed_tools=["read"],
        subagent_manifest={
            "name": "workflow-agent",
            "description": "test",
            "system_prompt": "do work",
        },
    )
    deps = SimpleNamespace(
        tools=SimpleNamespace(
            get=lambda name: tool
            if name == "sub_agent"
            else SimpleNamespace(name=name)
            if name == "read"
            else None,
            names=lambda: ["read", "sub_agent"],
        ),
        capability_catalog=None,
    )
    context = ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        session_id="s",
        capability_catalog=catalog,
        session_scope=Scope(kind="none", tool_owners=frozenset()),
        task_runtime=ParallelTaskExtras(task_runtime=TaskRuntimeContext(is_fork=False)),
    )

    dispatched = asyncio.run(
        _dispatch_skill_execution_strategy_result(
            deps=cast(AgentRunnerDeps, deps),
            tool_ctx=context,
            result=result,
            plan=plan,
            runtime_control=result.runtime_control,
        )
    )

    assert not dispatched.is_error, dispatched.content
    assert len(seen_contexts) == 1
    assert catalog.agent_entries == ()
    assert seen_contexts[0].invoked_skill_state["active_invocation"]["allowed_tools_override"] == [
        "read"
    ]
