from __future__ import annotations

import asyncio
import json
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
from prismclaw.engine.execution.checkpoint import RunSnapshot, build_empty_run_snapshot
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
    resolve_designated_in_scope,
    review_activation_error_code,
    review_contract_for_auto_activation,
)
from prismclaw.engine.experts.scope import Scope
from prismclaw.engine.toolkit.builtin.skill_activate import ActivateSkillTool
from prismclaw.engine.toolkit.document_review.profile import ReviewProfileError
from prismclaw.engine.toolkit.registry.discovery import SkillSearchTool
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.agent.domains import SkillSource
from prismclaw.schema.agent.task_types import DeliveryContract
from prismclaw.schema.agent.types import RunRequest
from prismclaw.schema.content.content_types import RuntimeControlArtifact, ToolSkillInvocation
from prismclaw.schema.content.context import ContextBlock, ContextPackLayout
from prismclaw.schema.services.skills import (
    SkillExecutionStrategy,
    SkillIdentity,
    SkillInvocation,
    SkillInvocationState,
    SkillManifest,
)
from tests.support import review_contract_json


def _entry(
    name: str,
    owner: str | None = None,
    *,
    source: SkillSource = SkillSource.BUNDLED,
    file_path: str = "",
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
            allowed_tools=["submit_document_review"] if file_path else None,
            file_path=file_path,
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
            invocation_state=SkillInvocationState(
                skill_name=invocation.skill_name,
                identities=[SkillIdentity.from_entry(resolved_entry)],
                is_active=True,
            ),
        )


def _activate_designated(
    context: ToolContext,
    runtime: _RecordingSkillRuntime,
    skill_name: str | list[str],
    *,
    persisted_contract: DeliveryContract | None = None,
    snapshot: RunSnapshot | None = None,
    request_out: list[RunRequest] | None = None,
) -> SkillInvocationState | None:
    request = RunRequest(
        session_id="s",
        workspace_id="w",
        agent_id="a",
        user_message="perform the task",
        designated_skills=[skill_name] if isinstance(skill_name, str) else skill_name,
        sandbox_policy=None,
    )
    deps = SimpleNamespace(
        skill_runtime=runtime,
        tools=SimpleNamespace(names=lambda: [], get=lambda _name: None),
    )
    if request_out is not None:
        request_out.append(request)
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
                snapshot or build_empty_run_snapshot("s"),
                context,
                None,
                [],
                persisted_contract=persisted_contract,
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
    assert [identity.expert_name for identity in state.identities] == ["writer"]
    assert runtime.resolved_entries == [entry]


def test_search_result_qualified_ids_activate_each_duplicate_owner() -> None:
    contract = _entry("review", "test-expert-a")
    corporate = _entry("review", "test-expert-b")
    catalog = RuntimeCatalog(skill_entries=(contract, corporate))
    context = _context(catalog, owners=frozenset({"test-expert-a", "test-expert-b"}))
    search = SkillSearchTool(capability_catalog=catalog)
    search_result = asyncio.run(
        search.execute(
            {
                "query_zh": "审查",
                "query_en": "review",
            },
            context,
        )
    )
    search_text = search_result.content[0].text
    assert isinstance(search_text, str)
    # 用测试自己造的 fixture 名做断言，不写死具体专家名（资产演进不影响）。
    expected_refs = (
        f"{contract.expert_name}:{contract.name}",
        f"{corporate.expert_name}:{corporate.name}",
    )
    for expected_ref in expected_refs:
        assert f"`{expected_ref}`" in search_text

    for expected_ref, expected_entry in (
        (expected_refs[0], contract),
        (expected_refs[1], corporate),
    ):
        runtime = _RecordingSkillRuntime()
        activate = ActivateSkillTool(skill_runtime=runtime)  # type: ignore[arg-type]
        result = asyncio.run(activate.execute({"skill_name": expected_ref}, context))
        assert not result.is_error, result.content
        assert runtime.resolved_entries == [expected_entry]


def test_qualified_designated_id_selects_owner_when_base_has_same_name() -> None:
    base = _entry("draft")
    package = _entry("draft", "writer")
    catalog = RuntimeCatalog(skill_entries=(base, package))
    context = _context(catalog, owners=frozenset({"writer"}))
    runtime = _RecordingSkillRuntime()

    state = _activate_designated(context, runtime, "writer:draft")

    assert state is not None
    assert [identity.expert_name for identity in state.identities] == ["writer"]
    assert runtime.resolved_entries == [package]
    assert context.skill_view().surface.by_name["draft"] is base.manifest


def test_normalize_skill_ref_preserves_dots_in_canonical_mcp_name() -> None:
    from prismclaw.schema.services.skills import normalize_skill_ref

    assert normalize_skill_ref("server:prompt.name") == "server:prompt.name"
    assert normalize_skill_ref("writer.draft") == "writer:draft"


def test_mcp_prompt_name_with_dot_is_resolved_before_dot_alias_normalization() -> None:
    entry = _entry("server:prompt.name", source=SkillSource.MCP)
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog)

    manifest, error = resolve_designated_in_scope(context.skill_view(), "server:prompt.name")

    assert error == ""
    assert manifest is entry.manifest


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


def test_mcp_and_expert_qualified_id_collision_is_rejected(tmp_path: Path) -> None:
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

    with pytest.raises(SkillActivationError, match="skill_name_conflict:server:prompt"):
        _try_auto_activate_skill(
            user_message="server:prompt",
            capability_catalog=catalog,
            view=context.skill_view(),
            workspace_path=str(tmp_path),
        )


def test_base_name_stays_available_with_multiple_owner_collisions() -> None:
    base = _entry("shared")
    alpha = _entry("shared", "alpha")
    beta = _entry("shared", "beta")
    view = _context(
        RuntimeCatalog(skill_entries=(base, alpha, beta)),
        owners=frozenset({"alpha", "beta"}),
    ).skill_view()

    assert view.surface.by_name["shared"] is base.manifest
    assert view.surface.by_owner[None] == ("shared",)
    assert "shared" not in view.surface.ambiguous_qualified_ids
    assert view.surface.by_qualified_id["alpha:shared"] is alpha.manifest
    assert view.surface.by_qualified_id["beta:shared"] is beta.manifest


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
    assert [identity.expert_name for identity in state.identities] == ["beta"]
    assert runtime.resolved_entries == [beta]


def test_merge_deduplicates_by_identity_not_bare_name() -> None:
    alpha = SkillIdentity(name="shared", expert_name="alpha", origin="expert")
    beta = SkillIdentity(name="shared", expert_name="beta", origin="expert")
    first = SkillInvocationState(skill_name="shared", identities=[alpha])
    second = SkillInvocationState(skill_name="shared", identities=[beta])

    merged = RunPreparer._merge_invocations(first, [second])
    repeated = RunPreparer._merge_invocations(first, [first])

    assert merged is not None
    assert merged.skill_name == "shared"
    assert merged.identities == [alpha, beta]
    assert repeated is not None
    assert repeated.identities == [alpha]


def test_model_activation_distinguishes_same_name_owner(tmp_path: Path) -> None:
    alpha = _entry("shared", "alpha")
    beta = _entry("shared", "beta")
    catalog = RuntimeCatalog(skill_entries=(alpha, beta))
    context = _context(catalog, owners=frozenset({"alpha", "beta"}))
    context.workspace_path = tmp_path
    context.invoked_skill_state = {
        "active_invocation": SkillInvocationState(
            skill_name="shared",
            identities=[SkillIdentity.from_entry(alpha)],
            is_active=True,
        )
    }

    switched = _model_activate(context, catalog, "beta:shared")
    assert not switched.is_error
    assert switched.runtime_control is not None

    context.invoked_skill_state = {
        "active_invocation": SkillInvocationState(
            skill_name="shared",
            identities=[SkillIdentity.from_entry(beta)],
            is_active=True,
        )
    }
    repeated = _model_activate(context, catalog, "beta:shared")
    assert not repeated.is_error
    assert repeated.runtime_control is None
    assert "已处于激活状态" in repeated.content[0].text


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
    # 造一个 owner 不在当前 scope 内的技能，验证越界 ref 的错误码一致。
    # 用 entry 的名字动态构造期望值，不写死具体技能名。
    entry = _entry("nda-review", "test-expert-out-of-scope")
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog, owners=frozenset({"test-expert-a"}))
    expected_code = f"skill_not_in_scope:{entry.name}"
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
        limit: int = 5,
    ) -> list[SkillDiscoveryEntry]:
        seen_surfaces.append(surface)
        return original_search(
            self,
            query,
            surface=surface,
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
                identity=SkillIdentity(name="manual"),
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
            visible_tool_names=set(),
        )

    first = await _build()
    second = await _build()

    reminder = "[已自动激活技能“manual”，该技能现已对当前任务生效。]"
    assert first.projection.appended_messages == [{"role": "user", "content": reminder}]
    assert second.projection.appended_messages == []
    assert request.auto_activation is None
    assert search_calls == 0


# ── 交付契约随激活路径收集 ────────────────────────────────────────


def _profile_skill(tmp_path, name: str = "review") -> str:
    path = tmp_path / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\nname: review\ndescription: review\nallowed_tools: [submit_document_review]\n---\n",
        encoding="utf-8",
    )
    (path.parent / "review_profile.json").write_text(
        json.dumps(
            {
                "schema": "document-review-profile-v1",
                "version": "1.0.0",
                "finding_schema": {
                    "properties": {"severity": {"type": "string", "enum": ["high"]}}
                },
                "report": {
                    "title": "审阅报告",
                    "filename_suffix": "_审阅报告.md",
                    "source_note": "来源说明",
                    "disclaimer": "免责声明",
                    "fields": [],
                },
                "annotation": {
                    "badge_field": "severity",
                    "labels": {"high": "高"},
                    "colors": {"high": "ff0000"},
                    "context_fields": [],
                    "footer": "AI 辅助审阅",
                },
            }
        ),
        encoding="utf-8",
    )
    return str(path)


def test_gesture_activation_collects_delivery_contract(tmp_path) -> None:
    entry = _entry(
        "nonlit-review-contract",
        file_path=_profile_skill(tmp_path),
    )
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog)

    gesture = _try_auto_activate_skill(
        user_message="/nonlit-review-contract 审查这份合同",
        capability_catalog=catalog,
        view=context.skill_view(),
        workspace_path=None,
    )
    assert gesture is not None
    contract = review_contract_for_auto_activation(context.skill_view(), gesture)
    assert contract is not None
    assert contract.name == "nonlit-review-contract"


def test_gesture_contract_uses_exact_owner_when_bare_name_ambiguous(tmp_path) -> None:
    alpha = _entry("review", "alpha")
    beta = _entry(
        "review",
        "beta",
        file_path=_profile_skill(tmp_path, "beta"),
    )
    catalog = RuntimeCatalog(skill_entries=(alpha, beta))
    context = _context(catalog, owners=frozenset({"alpha", "beta"}))

    gesture = _try_auto_activate_skill(
        user_message="/beta:review 审查合同",
        capability_catalog=catalog,
        view=context.skill_view(),
        workspace_path=None,
    )

    assert gesture is not None
    assert gesture.resolved_entry is beta
    contract = review_contract_for_auto_activation(context.skill_view(), gesture)
    assert contract is not None
    assert contract.name == "beta:review"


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
    assert review_contract_for_auto_activation(context.skill_view(), gesture) is None


def test_search_matched_activation_does_not_impose_contract() -> None:
    entry = _entry("nonlit-review-contract")
    catalog = RuntimeCatalog(skill_entries=(entry,))
    view = _context(catalog).skill_view()

    # 搜索命中路径以 source="system" 标记：同一技能、同一 manifest，不产生契约。
    activation = SimpleNamespace(
        artifact=SimpleNamespace(
            skill_invocation=ToolSkillInvocation(
                skill_name="nonlit-review-contract",
                task_context="帮我看看合同",
                source="system",
                identity=SkillIdentity(name="nonlit-review-contract"),
            )
        )
    )
    assert review_contract_for_auto_activation(view, activation) is None


def test_broken_profile_from_activation_fails_loudly(tmp_path) -> None:
    skill_path = tmp_path / "broken" / "SKILL.md"
    skill_path.parent.mkdir()
    skill_path.write_text("---\nname: broken\ndescription: broken\n---\n", encoding="utf-8")
    (skill_path.parent / "review_profile.json").write_text("{}", encoding="utf-8")
    entry = _entry("broken", file_path=str(skill_path))
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog)

    gesture = _try_auto_activate_skill(
        user_message="/broken do it",
        capability_catalog=catalog,
        view=context.skill_view(),
        workspace_path=None,
    )
    assert gesture is not None
    with pytest.raises(ReviewProfileError) as exc_info:
        review_contract_for_auto_activation(context.skill_view(), gesture)
    assert review_activation_error_code(exc_info.value).startswith("invalid_review_profile:")


def test_recovery_without_current_manifest_keeps_persisted_contract() -> None:
    from prismclaw.engine.execution.skills.scope_activation import (
        review_contract_for_manifests,
    )

    persisted = DeliveryContract(
        name="expert:review",
        profile_json=review_contract_json(),
    )
    assert review_contract_for_manifests([], existing=persisted) is persisted


def test_second_review_engine_in_same_batch_is_rejected(tmp_path) -> None:
    from prismclaw.engine.execution.skills.scope_activation import (
        review_contract_for_manifests,
    )
    from prismclaw.engine.toolkit.document_review.profile import ReviewBindingError

    alpha = _entry("review", "alpha", file_path=_profile_skill(tmp_path / "alpha"))
    beta = _entry("review", "beta", file_path=_profile_skill(tmp_path / "beta"))
    with pytest.raises(ReviewBindingError, match="同时激活") as exc_info:
        review_contract_for_manifests(
            [
                ("alpha:review", alpha.manifest),
                ("beta:review", beta.manifest),
            ]
        )
    assert review_activation_error_code(exc_info.value) == ("review_engine_identity_ambiguous")


class _FailingSkillRuntime:
    def build_skill_execution(self, *_args, **_kwargs):
        raise RuntimeError("skill body unavailable")


def test_failed_review_activation_does_not_create_contract(tmp_path) -> None:
    entry = _entry("review", "alpha", file_path=_profile_skill(tmp_path / "alpha"))
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog, owners=frozenset({"alpha"}))
    requests: list[RunRequest] = []

    state = _activate_designated(
        context,
        cast(_RecordingSkillRuntime, _FailingSkillRuntime()),
        "alpha:review",
        request_out=requests,
    )

    assert state is None
    assert requests[0].review_contract is None


def test_failed_review_activation_keeps_persisted_contract(tmp_path) -> None:
    from prismclaw.engine.toolkit.document_review.profile import contract_for_skill

    entry = _entry("review", "alpha", file_path=_profile_skill(tmp_path / "alpha"))
    catalog = RuntimeCatalog(skill_entries=(entry,))
    context = _context(catalog, owners=frozenset({"alpha"}))
    persisted = contract_for_skill(entry.manifest, skill_ref="alpha:review")
    requests: list[RunRequest] = []

    _activate_designated(
        context,
        cast(_RecordingSkillRuntime, _FailingSkillRuntime()),
        "alpha:review",
        persisted_contract=persisted,
        request_out=requests,
    )

    assert requests[0].review_contract == persisted


def test_rebinding_to_another_qualified_skill_is_rejected(tmp_path) -> None:
    from prismclaw.engine.execution.skills.scope_activation import (
        review_contract_for_manifests,
    )
    from prismclaw.engine.toolkit.document_review.profile import ReviewBindingError

    alpha = _entry("review", "alpha", file_path=_profile_skill(tmp_path / "alpha"))
    beta = _entry("review", "beta", file_path=_profile_skill(tmp_path / "beta"))
    existing = review_contract_for_manifests([("alpha:review", alpha.manifest)])
    assert existing is not None
    with pytest.raises(ReviewBindingError, match="不能同时激活或改绑") as exc_info:
        review_contract_for_manifests([("beta:review", beta.manifest)], existing=existing)
    assert review_activation_error_code(exc_info.value) == ("review_engine_binding_immutable")


def test_reactivating_same_qid_with_changed_profile_is_rejected(tmp_path) -> None:
    from prismclaw.engine.execution.skills.scope_activation import (
        review_contract_for_manifests,
    )
    from prismclaw.engine.toolkit.document_review.profile import ReviewBindingError

    skill_path = Path(_profile_skill(tmp_path / "alpha"))
    entry = _entry("review", "alpha", file_path=str(skill_path))
    existing = review_contract_for_manifests([("alpha:review", entry.manifest)])
    assert existing is not None
    profile_path = skill_path.parent / "review_profile.json"
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    profile["report"]["title"] = "新标题"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")

    with pytest.raises(ReviewBindingError, match="profile 已变化"):
        review_contract_for_manifests(
            [("alpha:review", entry.manifest)],
            existing=existing,
            incoming_qids=frozenset({"alpha:review"}),
        )

    # 恢复时既有 active 身份不属于本批新增激活，不重读已变化的专家文件。
    assert (
        review_contract_for_manifests(
            [("alpha:review", entry.manifest)],
            existing=existing,
            incoming_qids=frozenset(),
        )
        is existing
    )

    beta = _entry("review", "beta", file_path=_profile_skill(tmp_path / "beta"))
    assert (
        review_contract_for_manifests(
            [("alpha:review", entry.manifest), ("beta:review", beta.manifest)],
            existing=existing,
            incoming_qids=frozenset(),
        )
        is existing
    )
    with pytest.raises(ReviewBindingError, match="不能同时激活或改绑"):
        review_contract_for_manifests(
            [("alpha:review", entry.manifest), ("beta:review", beta.manifest)],
            existing=existing,
            incoming_qids=frozenset({"beta:review"}),
        )
