from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

import pytest

from prismclaw.app.web.chat.chat_mentions import extract_mentions
from prismclaw.engine.context.projection_models import ProjectionMessageSet
from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
    SkillCatalogEntry,
)
from prismclaw.engine.execution.capabilities.discovery_runtime import (
    SkillDiscoveryEntry,
    SkillDiscoveryRuntime,
)
from prismclaw.engine.execution.capabilities.view import SkillSurface, SkillView
from prismclaw.engine.execution.checkpoint import RunSnapshot
from prismclaw.engine.execution.delivery.contracts import UnknownDeliveryContractError
from prismclaw.engine.execution.loop.deps import AgentRunnerDeps
from prismclaw.engine.execution.loop.preparer import RunPreparer
from prismclaw.engine.execution.query import turn_preparation as turn_preparation_module
from prismclaw.engine.execution.query._turn_helpers import (
    DynamicContextResult,
    _try_auto_activate_skill,
)
from prismclaw.engine.execution.query.turn_preparation import QueryTurnPreparator
from prismclaw.engine.execution.request._prompt_types import PromptInputs, SystemPromptResult
from prismclaw.engine.execution.skills.runtime import SkillRuntime
from prismclaw.engine.execution.skills.scope_activation import (
    SkillActivationError,
    contracts_for_auto_activation,
)
from prismclaw.engine.experts.scope import Scope
from prismclaw.engine.toolkit.builtin.skill_activate import ActivateSkillTool
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.infra.config.capability_policy import CapabilityPolicySnapshot
from prismclaw.schema.agent.domains import SkillSource
from prismclaw.schema.agent.types import RunRequest
from prismclaw.schema.content.content_types import RuntimeControlArtifact, ToolSkillInvocation
from prismclaw.schema.content.context import ContextBlock, ContextPackLayout
from prismclaw.schema.services.skills import (
    SkillExecutionStrategy,
    SkillInvocation,
    SkillInvocationState,
    SkillManifest,
)


def _entry(
    name: str,
    owner: str | None = None,
    *,
    source: SkillSource = SkillSource.BUNDLED,
    delivery_contract: str | None = None,
) -> SkillCatalogEntry:
    return SkillCatalogEntry(
        name=name,
        description=f"{name} description",
        location=f"/{owner or 'base'}/{name}/SKILL.md",
        instructions="",
        manifest=SkillManifest(
            name=name,
            body="SKILL BODY",
            source=source,
            delivery_contract=delivery_contract,
        ),
        expert_name=owner,
    )


def _context(
    catalog: RuntimeCatalog,
    *,
    owners: frozenset[str] = frozenset(),
) -> ToolContext:
    return ToolContext(
        workspace_id="w",
        workspace_path=Path("/tmp"),
        session_id="s",
        capability_catalog=catalog,
        capability_policy=CapabilityPolicySnapshot(version=1, states={}),
        session_scope=Scope(kind="none", tool_owners=owners),
    )


class _RecordingSkillRuntime:
    def __init__(self) -> None:
        self.resolved_entries: list[SkillCatalogEntry] = []

    def build_skill_execution(
        self,
        invocation: SkillInvocation,
        *,
        workspace_path: Path,
        resolved_entry: SkillCatalogEntry,
        skill_view: SkillView,
    ) -> SkillExecutionStrategy:
        self.resolved_entries.append(resolved_entry)
        return SkillExecutionStrategy(
            skill_name=invocation.skill_name,
            expert_name=resolved_entry.expert_name,
            invocation_state=SkillInvocationState(
                skill_name=invocation.skill_name,
                expert_name=resolved_entry.expert_name,
                is_active=True,
            ),
        )


def _activate_designated(
    context: ToolContext,
    runtime: _RecordingSkillRuntime,
    skill_name: str | list[str],
) -> SkillInvocationState | None:
    request = RunRequest(
        session_id="s",
        workspace_id="w",
        agent_id="a",
        user_message="perform the task",
        designated_skills=[skill_name] if isinstance(skill_name, str) else skill_name,
        sandbox_policy=None,
    )
    deps = SimpleNamespace(skill_runtime=runtime)
    preparer = RunPreparer(
        request,
        cast(AgentRunnerDeps, deps),
        tool_workspace_path=Path("/tmp"),
    )
    with patch(
        "prismclaw.engine.execution.loop.preparer.project_active_skill_invocation",
        lambda **kwargs: None,
    ):
        return asyncio.run(
            preparer._activate_designated_skills(
                request,
                cast(AgentRunnerDeps, deps),
                Path("/tmp"),
                cast(RunSnapshot, SimpleNamespace()),
                context,
                None,
                [],
            )
        )


def _model_activate(context: ToolContext, catalog: RuntimeCatalog, skill_name: str) -> object:
    tool = ActivateSkillTool(skill_runtime=SkillRuntime(capability_catalog=catalog))
    return asyncio.run(tool.execute({"skill_name": skill_name}, context))


def test_scope_skill_activatable_by_gesture_designated_and_model() -> None:
    """可见性只由专家作用域决定，三条激活路径对一个在域内技能应当一致。"""
    entry = _entry("manual")
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog)

    gesture = _try_auto_activate_skill(
        user_message="/manual finish the task",
        capability_catalog=catalog,
        view=context.skill_view(),
        workspace_path=None,
    )
    assert gesture is not None
    assert gesture.resolved_entry is entry
    assert gesture.artifact.skill_invocation is not None
    assert gesture.artifact.skill_invocation.skill_name == "manual"

    runtime = _RecordingSkillRuntime()
    designated = _activate_designated(context, runtime, "manual")
    assert designated is not None and designated.is_active
    assert runtime.resolved_entries == [entry]

    model_result = _model_activate(context, catalog, "manual")
    assert not model_result.is_error, model_result.content


def test_qualified_designated_id_activates_selected_owner_with_bare_invocation() -> None:
    entry = _entry("draft", "writer")
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog, owners=frozenset({"writer"}))
    runtime = _RecordingSkillRuntime()
    mentions = extract_mentions("<|skill|writer%3Adraft|> perform")

    assert mentions.skills == ["writer:draft"]
    designated = mentions.skills
    state = _activate_designated(context, runtime, designated[0])

    assert state is not None
    assert state.skill_name == "draft"
    assert state.expert_name == "writer"
    assert runtime.resolved_entries == [entry]


def test_qualified_designated_id_does_not_override_base_name_conflict() -> None:
    base = _entry("draft")
    package = _entry("draft", "writer")
    catalog = RuntimeCatalog(skill_entries=(base, package))
    context = _context(catalog, owners=frozenset({"writer"}))
    runtime = _RecordingSkillRuntime()

    with pytest.raises(SkillActivationError) as exc_info:
        _activate_designated(context, runtime, "writer:draft")
    assert exc_info.value.error_code == "skill_not_in_scope:writer:draft"
    assert runtime.resolved_entries == []


def test_mcp_canonical_name_is_not_parsed_as_expert_qualified_id() -> None:
    entry = _entry("server:prompt", source=SkillSource.MCP)
    out_of_scope_expert = _entry("prompt", "server")
    catalog = RuntimeCatalog(skill_entries=(entry, out_of_scope_expert))
    context = _context(catalog)

    gesture = _try_auto_activate_skill(
        user_message="/server:prompt finish the task",
        capability_catalog=catalog,
        view=context.skill_view(),
        workspace_path=None,
    )
    assert gesture is not None
    assert gesture.resolved_entry is entry
    assert gesture.artifact.skill_invocation is not None
    assert gesture.artifact.skill_invocation.skill_name == "server:prompt"

    runtime = _RecordingSkillRuntime()
    state = _activate_designated(context, runtime, "server:prompt")
    assert state is not None
    assert state.skill_name == "server:prompt"
    assert runtime.resolved_entries == [entry]


def test_mcp_and_expert_qualified_id_collision_is_rejected() -> None:
    mcp = _entry("server:prompt", source=SkillSource.MCP)
    expert = _entry("prompt", "server")
    catalog = RuntimeCatalog(skill_entries=(mcp, expert))
    context = _context(catalog, owners=frozenset({"server"}))
    runtime = _RecordingSkillRuntime()

    with pytest.raises(SkillActivationError) as gesture_error:
        _try_auto_activate_skill(
            user_message="/server:prompt finish the task",
            capability_catalog=catalog,
            view=context.skill_view(),
            workspace_path=None,
        )
    assert gesture_error.value.error_code == "skill_name_conflict:server:prompt"

    with pytest.raises(SkillActivationError) as designated_error:
        _activate_designated(context, runtime, "server:prompt")
    assert designated_error.value.error_code == "skill_name_conflict:server:prompt"
    assert runtime.resolved_entries == []


def test_qualified_designated_id_selects_the_requested_package_version() -> None:
    alpha = _entry("shared", "alpha")
    beta = _entry("shared", "beta")
    catalog = RuntimeCatalog(skill_entries=(alpha, beta))
    context = _context(catalog, owners=frozenset({"alpha", "beta"}))
    runtime = _RecordingSkillRuntime()

    model_result = _model_activate(context, catalog, "shared")
    assert model_result.is_error
    assert model_result.content[0].text == "skill_not_in_scope:shared"

    state = _activate_designated(context, runtime, "beta:shared")

    assert state is not None
    assert state.skill_name == "shared"
    assert state.expert_name == "beta"
    assert runtime.resolved_entries == [beta]


def test_same_turn_cross_package_name_conflict_is_rejected_before_activation() -> None:
    alpha = _entry("shared", "alpha")
    beta = _entry("shared", "beta")
    catalog = RuntimeCatalog(skill_entries=(alpha, beta))
    context = _context(catalog, owners=frozenset({"alpha", "beta"}))
    runtime = _RecordingSkillRuntime()

    with pytest.raises(SkillActivationError) as exc_info:
        _activate_designated(context, runtime, ["alpha:shared", "beta:shared"])

    assert exc_info.value.error_code == "skill_name_conflict:shared"
    assert runtime.resolved_entries == []


def test_out_of_scope_ref_has_same_code_for_model_designated_and_gesture(
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = _entry("nda-review", "contract-law")
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog, owners=frozenset({"ai-law"}))
    expected_code = "skill_not_in_scope:nda-review"
    caplog.set_level(logging.WARNING)

    model_result = _model_activate(context, catalog, entry.name)
    assert model_result.is_error
    assert model_result.content[0].text == expected_code

    caplog.clear()
    runtime = _RecordingSkillRuntime()
    with pytest.raises(SkillActivationError) as designated_error:
        _activate_designated(context, runtime, entry.name)
    assert designated_error.value.error_code == expected_code
    assert runtime.resolved_entries == []
    assert expected_code in caplog.text

    caplog.clear()
    with pytest.raises(SkillActivationError) as gesture_error:
        _try_auto_activate_skill(
            user_message=f"/{entry.name}",
            capability_catalog=catalog,
            view=context.skill_view(),
            workspace_path=None,
        )
    assert gesture_error.value.error_code == expected_code
    assert expected_code in caplog.text


def test_single_search_uses_view_surface_and_selected_entry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    entry = _entry("manual")
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog)
    view = context.skill_view()
    seen_surfaces: list[SkillSurface] = []
    original_search = SkillDiscoveryRuntime.search

    def _spy_search(
        self: SkillDiscoveryRuntime,
        query: str,
        *,
        surface: SkillSurface,
        workspace_path: Path,
        limit: int = 5,
    ) -> list[SkillDiscoveryEntry]:
        seen_surfaces.append(surface)
        return original_search(
            self,
            query,
            surface=surface,
            workspace_path=workspace_path,
            limit=limit,
        )

    monkeypatch.setattr(SkillDiscoveryRuntime, "search", _spy_search)
    activation = _try_auto_activate_skill(
        user_message="manual",
        capability_catalog=catalog,
        view=view,
        workspace_path=str(tmp_path),
    )

    assert activation is not None
    assert activation.resolved_entry is entry
    assert seen_surfaces == [view.surface]


class _EmptyAssembler:
    async def assemble(self, **kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(
            messages=[],
            context_layout=ContextPackLayout(),
            task_profile=None,
        )


@pytest.mark.asyncio
async def test_turn_preparation_reuses_auto_activation_without_repeat_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _empty_suffix(*args: object, **kwargs: object) -> SystemPromptResult:
        return SystemPromptResult.from_blocks([])

    def _no_delta(**kwargs: object) -> list[ContextBlock]:
        return []

    def _no_runtime_status(context: object) -> list[ContextBlock]:
        return []

    search_calls = 0

    def _counting_search(
        self: SkillDiscoveryRuntime,
        query: str,
        *,
        surface: SkillSurface,
        workspace_path: Path,
        limit: int = 5,
    ) -> list[SkillDiscoveryEntry]:
        nonlocal search_calls
        search_calls += 1
        return []

    monkeypatch.setattr(turn_preparation_module, "build_per_turn_suffix", _empty_suffix)
    monkeypatch.setattr(turn_preparation_module, "build_capability_delta_blocks", _no_delta)
    monkeypatch.setattr(turn_preparation_module, "_build_runtime_status_blocks", _no_runtime_status)
    monkeypatch.setattr(SkillDiscoveryRuntime, "search", _counting_search)

    async def _empty_l1(session_id: str, *, query: str | None = None) -> list[object]:
        # L1 快照恒加载（复杂度开关已删除），本用例不关心记忆，返回空即可；
        # 不给替身会走 AttributeError→except 分支，每轮刷 warning 日志。
        return []

    deps = SimpleNamespace(
        context_assembler=_EmptyAssembler(),
        context_memory_provider=SimpleNamespace(get_l1_snapshot=_empty_l1),
        capability_catalog=RuntimeCatalog(),
        hooks=None,
        task_request_policy=SimpleNamespace(runtime_strategy_notes=lambda profile: []),
        tree=None,
        state=None,
        config=SimpleNamespace(
            context=SimpleNamespace(
                budget=SimpleNamespace(system_zone_tokens=4096, dynamic_zone_tokens=4096)
            )
        ),
        tools=None,
        ports=None,
    )
    request = RunRequest(
        session_id="s",
        workspace_id="w",
        agent_id="a",
        user_message="manual",
        sandbox_policy=None,
        auto_activation=RuntimeControlArtifact(
            skill_name="manual",
            skill_invocation=ToolSkillInvocation(
                skill_name="manual",
                task_context="manual",
                source="user",
            ),
        ),
    )
    prompt_inputs = PromptInputs(session_id="s", workspace_id="w", agent_id="a")
    frozen_result = SystemPromptResult.from_blocks([])
    message_set = ProjectionMessageSet(messages=[], meta_messages=[], appended_messages=[])
    preparator = QueryTurnPreparator()

    async def _build() -> DynamicContextResult:
        return await preparator.build(
            request=request,
            deps=cast(AgentRunnerDeps, deps),
            prompt_inputs=prompt_inputs,
            frozen_result=frozen_result,
            history_budget=4096,
            attachment_guidance=None,
            message_set=message_set,
        )

    first = await _build()
    second = await _build()

    reminder = "[已自动激活技能“manual”，该技能现已对当前任务生效。]"
    assert first.projection.appended_messages == [{"role": "user", "content": reminder}]
    assert second.projection.appended_messages == []
    assert request.auto_activation is None
    assert search_calls == 0


# ── 交付契约随激活路径收集（v2 §3.3）────────────────────────────────
# 手势 = 用户显式指定技能，契约必须与 designated_skills 同等收集；搜索命中
# 是模糊匹配，不把交付承诺强加给一次关键词命中。曾经两条 auto 路径都不收集，
# 导致 `/review` 这类入口技能激活了却拿不到契约，终态门禁与 outbox 独占写失效。


def test_gesture_activation_collects_delivery_contract() -> None:
    entry = _entry("commercial-review-workflow", delivery_contract="contract-review")
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog)

    gesture = _try_auto_activate_skill(
        user_message="/commercial-review-workflow 审查这份合同",
        capability_catalog=catalog,
        view=context.skill_view(),
        workspace_path=None,
    )
    assert gesture is not None
    assert contracts_for_auto_activation(context.skill_view(), gesture) == ("contract-review",)


def test_gesture_activation_without_contract_collects_nothing() -> None:
    entry = _entry("manual")
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog)

    gesture = _try_auto_activate_skill(
        user_message="/manual finish the task",
        capability_catalog=catalog,
        view=context.skill_view(),
        workspace_path=None,
    )
    assert gesture is not None
    assert contracts_for_auto_activation(context.skill_view(), gesture) == ()


def test_search_matched_activation_does_not_impose_contract() -> None:
    entry = _entry("commercial-review-workflow", delivery_contract="contract-review")
    catalog = RuntimeCatalog(skill_entries=(entry,))
    view = _context(catalog).skill_view()

    # 搜索命中路径以 source="system" 标记：同一技能、同一 manifest，不产生契约。
    activation = SimpleNamespace(
        artifact=SimpleNamespace(
            skill_invocation=ToolSkillInvocation(
                skill_name="commercial-review-workflow",
                task_context="帮我看看合同",
                source="system",
            )
        )
    )
    assert contracts_for_auto_activation(view, activation) == ()


def test_unknown_contract_from_activation_fails_loudly() -> None:
    entry = _entry("broken", delivery_contract="not-registered")
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog)

    gesture = _try_auto_activate_skill(
        user_message="/broken do it",
        capability_catalog=catalog,
        view=context.skill_view(),
        workspace_path=None,
    )
    assert gesture is not None
    with pytest.raises(UnknownDeliveryContractError):
        contracts_for_auto_activation(context.skill_view(), gesture)
