from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
from prismclaw.engine.execution.capabilities.view import derive_skill_view
from prismclaw.engine.execution.loop.deps import AgentRunnerDeps, ExpertBundle
from prismclaw.engine.execution.query._catalog_builder import _build_available_skills_catalog
from prismclaw.engine.execution.query._static_context_types import (
    StaticContextResult,
    StaticTurnShellCache,
)
from prismclaw.engine.execution.query.context_preparation import (
    _EXPERT_PERSONA_DEGRADED,
    StaticContextBuilder,
)
from prismclaw.engine.execution.request._prompt_types import (
    PromptInputs,
    _wrap_xml,
)
from prismclaw.engine.execution.request.model_fallback import ModelSpec, register_model_spec
from prismclaw.engine.execution.request.system_prompt import experts_section
from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
from prismclaw.engine.experts.scope import Scope, build_session_scope
from prismclaw.engine.subagent.definition.manifest import AgentManifest
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.engine.toolkit.registry.tool_runtime import Tool
from prismclaw.infra.environment_catalog import EnvironmentCatalog
from prismclaw.schema.agent.session import SessionHeader
from prismclaw.schema.agent.types import RunRequest
from prismclaw.schema.services.experts import ExpertErrorCode, ExpertManifest, ExpertPackage
from prismclaw.schema.services.skills import SkillManifest
from prismclaw.schema.session.types import SessionTree
from prismclaw.schema.shared.utils import estimate_tokens


class _Tool:
    name = "read"
    description = "Read files"
    parameters = {"type": "object", "properties": {}}
    tool_class = "read"
    effect_class = "pure_read"
    expert_name = None


def _expert(root: Path, name: str, source: str, *, persona: str = "") -> ExpertPackage:
    root.mkdir(parents=True, exist_ok=True)
    manifest = ExpertManifest.model_validate(
        {
            "name": name,
            **({"expertType": "agent", "agentName": f"{name}-lead"} if source == "experts" else {}),
        }
    )
    graph_agents = (
        [
            AgentManifest(
                name=f"{name}-lead",
                description="Expert lead",
                system_prompt=persona,
            )
        ]
        if source == "experts"
        else []
    )
    return ExpertPackage(
        name=name,
        source=source,
        path=str(root),
        root_path=root,
        manifest=manifest,
        agents=graph_agents,
    )


def _write_agent(root: Path, agent_name: str, body: str) -> Path:
    path = root / "agents" / f"{agent_name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {agent_name}\ndescription: Expert agent\n---\n{body}",
        encoding="utf-8",
    )
    return path


def _deps(tmp_path: Path, expert: ExpertPackage | list[ExpertPackage]) -> SimpleNamespace:
    experts = expert if isinstance(expert, list) else [expert]
    builtin = ExpertRegistry(experts)
    registry = ToolRegistry()
    registry.register(cast(Tool, _Tool()))
    budget = SimpleNamespace(
        compute_history_budget=lambda **kwargs: 8000,
        window_tokens=100_000,
        system_zone_tokens=50_000,
        dynamic_zone_tokens=10_000,
    )

    async def get_bootstrap(_session_id: str) -> None:
        return None

    return SimpleNamespace(
        tools=registry,
        context_bootstrap_provider=SimpleNamespace(get_bootstrap=get_bootstrap),
        static_shell_cache=StaticTurnShellCache(),
        expert=ExpertBundle(
            environment_catalog=EnvironmentCatalog(
                expert_registry=builtin,
            ),
        ),
        config=SimpleNamespace(
            context=SimpleNamespace(
                budget=budget,
                compaction=SimpleNamespace(),
            )
        ),
        ports=None,
        session_queue=object(),
    )


def _request() -> SimpleNamespace:
    return SimpleNamespace(
        session_id="session-1",
        workspace_id="workspace-1",
        agent_id="agent-1",
        task_spec=None,
    )


def _tree() -> SessionTree:
    return SessionTree(
        header=SessionHeader(
            id="session-1",
            workspace_id="workspace-1",
            agent_id="agent-1",
            expert_id="writer",
            expert_activation_source="user",
        )
    )


async def _build(
    deps: SimpleNamespace,
    tree: SessionTree,
    *,
    model: str = "expert-test-model",
) -> StaticContextResult:
    return await StaticContextBuilder().build(
        request=cast(RunRequest, _request()),
        deps=cast(AgentRunnerDeps, deps),
        tree=tree,
        tool_workspace_path="/tmp/workspace",
        effective_model=model,
        visible_tool_names={"read"},
        session_scope=build_session_scope(tree.header, deps.expert.environment_catalog.snapshot()),
    )


@pytest.fixture
def prompt_profiles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "prismclaw.engine.execution.query.context_preparation.build_identity_text",
        lambda: "Base identity",
    )
    monkeypatch.setattr(
        "prismclaw.engine.execution.query.context_preparation.build_preferences_text",
        lambda: "Base preferences",
    )
    monkeypatch.setattr(
        "prismclaw.engine.execution.query.context_preparation._require_capability_catalog",
        lambda deps: RuntimeCatalog(tool_registry=deps.tools),
    )


@pytest.mark.asyncio
async def test_static_prompt_reads_agent_file_and_invalidates_persona_cache(
    tmp_path: Path,
    prompt_profiles: None,
) -> None:
    root = tmp_path / "expert"
    first_body = "First expert body."
    _write_agent(root, "writer-lead", first_body)
    deps = _deps(tmp_path, _expert(root, "writer", "experts", persona=first_body))
    tree = _tree()

    first = await _build(deps, tree)
    _write_agent(root, "writer-lead", "Second expert body.")
    second = await _build(deps, tree)

    # expert 是独立完整的一段（<expert_persona> 形态），且在 data_safety 之后；
    # principles 文案本身含 `<expert_persona>` 字样，故段计数/定位以 blocks 为准
    assert first_body in first.frozen_result.text
    expert_blocks = [b for b in first.frozen_result.blocks if b.source == "expert"]
    assert len(expert_blocks) == 1
    assert expert_blocks[0].content == _wrap_xml(
        "expert_persona", first.prompt_inputs.expert_persona
    )
    sources = [b.source for b in first.frozen_result.blocks]
    assert sources.index("role") < sources.index("data_safety") < sources.index("expert")
    assert "Second expert body." not in first.frozen_result.text
    assert "Second expert body." in second.frozen_result.text
    assert first_body not in second.frozen_result.text
    assert len(deps.static_shell_cache.entries) == 2


@pytest.mark.asyncio
async def test_persona_is_stable_across_turns_and_replaced_on_expert_switch(
    tmp_path: Path,
    prompt_profiles: None,
) -> None:
    writer_root = tmp_path / "writer"
    reviewer_root = tmp_path / "reviewer"
    _write_agent(writer_root, "writer-lead", "Writer persona")
    _write_agent(reviewer_root, "reviewer-lead", "Reviewer persona")
    deps = _deps(
        tmp_path,
        [
            _expert(writer_root, "writer", "experts", persona="Writer persona"),
            _expert(reviewer_root, "reviewer", "experts", persona="Reviewer persona"),
        ],
    )
    tree = _tree()

    first = await _build(deps, tree)
    second = await _build(deps, tree)
    tree.header.expert_id = "reviewer"
    switched = await _build(deps, tree)

    assert first.prompt_inputs.expert_persona == second.prompt_inputs.expert_persona
    assert first.frozen_result.text == second.frozen_result.text
    assert "Writer persona" in first.frozen_result.text
    assert "Reviewer persona" in switched.frozen_result.text
    assert "Writer persona" not in switched.frozen_result.text
    assert sum(1 for b in switched.frozen_result.blocks if b.source == "expert") == 1


@pytest.mark.asyncio
async def test_team_persona_contains_only_the_lead_agent_body(
    tmp_path: Path,
    prompt_profiles: None,
) -> None:
    root = tmp_path / "clinical-team"
    team = _expert(root, "clinical-team", "experts", persona="Lead persona")
    team.manifest = ExpertManifest.model_validate(
        {
            "name": "clinical-team",
            "expertType": "team",
            "agentName": "clinical-team-lead",
            "teamInfo": {
                "leadAgent": "clinical-team-lead",
                "memberAgents": ["medication-safety"],
            },
        }
    )
    assert team.agents
    team.agents.append(
        AgentManifest(
            name="medication-safety",
            description="Team member",
            system_prompt="Member persona must not be injected",
        )
    )
    _write_agent(root, "clinical-team-lead", "Lead persona")
    _write_agent(root, "medication-safety", "Member persona must not be injected")
    deps = _deps(tmp_path, team)
    tree = _tree()
    tree.header.expert_id = "clinical-team"

    result = await _build(deps, tree)

    assert "Lead persona" in result.frozen_result.text
    assert "Member persona must not be injected" not in result.frozen_result.text
    assert sum(1 for b in result.frozen_result.blocks if b.source == "expert") == 1


@pytest.mark.asyncio
async def test_session_without_expert_has_empty_persona(
    tmp_path: Path,
    prompt_profiles: None,
) -> None:
    root = tmp_path / "writer"
    _write_agent(root, "writer-lead", "Writer persona")
    deps = _deps(tmp_path, _expert(root, "writer", "experts", persona="Writer persona"))
    tree = _tree()
    tree.header.expert_id = None
    tree.header.expert_activation_source = None

    result = await _build(deps, tree)

    assert result.prompt_inputs.expert_persona == ""
    assert not any(b.source == "expert" for b in result.frozen_result.blocks)
    assert "Writer persona" not in result.frozen_result.text
    assert "Base identity" in result.frozen_result.text


@pytest.mark.asyncio
async def test_malformed_agent_frontmatter_degrades_without_blocking(
    tmp_path: Path,
    prompt_profiles: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    root = tmp_path / "expert"
    agent_path = root / "agents" / "writer-lead.md"
    agent_path.parent.mkdir(parents=True)
    agent_path.write_text(
        "---\nname: [broken\n---\nMalformed persona must not be injected",
        encoding="utf-8",
    )
    deps = _deps(tmp_path, _expert(root, "writer", "experts", persona="Cached persona"))
    events: list[tuple[ExpertErrorCode, dict[str, object]]] = []
    monkeypatch.setattr(
        "prismclaw.engine.experts.prompt_slot.emit_event",
        lambda code, **payload: events.append((code, payload)),
    )

    with caplog.at_level(logging.WARNING):
        result = await _build(deps, _tree())

    assert result.prompt_inputs.expert_persona == ""
    assert "Malformed persona must not be injected" not in result.frozen_result.text
    assert "Base identity" in result.frozen_result.text
    assert [code for code, _payload in events] == [ExpertErrorCode.EXPERT_UNAVAILABLE]
    assert "EXPERT_UNAVAILABLE" in caplog.text


@pytest.mark.asyncio
async def test_agent_read_failure_emits_unavailable_and_preserves_base_prompt(
    tmp_path: Path,
    prompt_profiles: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    root = tmp_path / "expert"
    expert = _expert(root, "writer", "experts", persona="Cached persona")
    deps = _deps(tmp_path, expert)
    tree = _tree()
    before = tree.header.model_dump()
    events: list[tuple[ExpertErrorCode, dict[str, object]]] = []
    monkeypatch.setattr(
        "prismclaw.engine.experts.prompt_slot.emit_event",
        lambda code, **payload: events.append((code, payload)),
    )

    with caplog.at_level(logging.WARNING):
        result = await _build(deps, tree)

    assert result.prompt_inputs.expert_persona == ""
    assert not any(b.source == "expert" for b in result.frozen_result.blocks)
    assert "Base identity" in result.frozen_result.text
    assert "<principles>" in result.frozen_result.text
    assert tree.header.model_dump() == before
    assert [code for code, _payload in events] == [ExpertErrorCode.EXPERT_UNAVAILABLE]
    assert "EXPERT_UNAVAILABLE" in caplog.text


@pytest.mark.asyncio
async def test_unloaded_expert_package_emits_unavailable_without_blocking(
    tmp_path: Path,
    prompt_profiles: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    other = _expert(tmp_path / "other", "other", "experts")
    deps = _deps(tmp_path, other)
    events: list[tuple[ExpertErrorCode, dict[str, object]]] = []
    monkeypatch.setattr(
        "prismclaw.engine.experts.prompt_slot.emit_event",
        lambda code, **payload: events.append((code, payload)),
    )

    with caplog.at_level(logging.WARNING):
        result = await _build(deps, _tree())

    assert result.prompt_inputs.expert_persona == ""
    assert "Base identity" in result.frozen_result.text
    assert [code for code, _payload in events] == [ExpertErrorCode.EXPERT_UNAVAILABLE]
    assert events[0][1]["expert_id"] == "writer"
    assert "EXPERT_UNAVAILABLE" in caplog.text


def _capture_events(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[ExpertErrorCode, dict[str, object]]]:
    events: list[tuple[ExpertErrorCode, dict[str, object]]] = []
    monkeypatch.setattr(
        "prismclaw.engine.experts.prompt_slot.emit_event",
        lambda code, **payload: events.append((code, payload)),
    )
    return events


@pytest.mark.asyncio
async def test_persona_within_s_budget_is_kept_and_measured_in_shell(
    tmp_path: Path,
    prompt_profiles: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """persona 放得下（w=32768 → s_budget=0.20w=6553）：不降级、不发事件。

    persona≈2800t，贴边非平凡——4t 夹具太弱，贴到真实余量
    （s_budget−基线壳≈2900t）才能在壳文案漂移挤压余量时第一时间红。
    """
    model = "expert-budget-fit"
    register_model_spec(ModelSpec(model_id=model, context_window=32_768, max_output_tokens=100))
    root = tmp_path / "expert"
    body = "专" * 3_111  # ≈2800t（CJK 0.90t/字符）
    _write_agent(root, "writer-lead", body)
    deps = _deps(tmp_path, _expert(root, "writer", "experts", persona=body))
    events = _capture_events(monkeypatch)

    result = await _build(deps, _tree(), model=model)

    assert result.prompt_inputs.expert_persona == body
    assert events == []
    assert "<expert_persona>" in result.frozen_result.text
    snapshot = result.shell_snapshot
    assert snapshot.resolved_budget.s_budget == 6553
    # fixed_prompt_tokens = 实测壳长（含 persona），与冻结段实测值逐段一致
    assert snapshot.fixed_prompt_tokens == sum(
        block.estimated_tokens for block in result.frozen_result.blocks
    )
    assert snapshot.fixed_prompt_tokens >= estimate_tokens(body)
    assert snapshot.resolved_budget.shell == min(
        snapshot.resolved_budget.s_budget, snapshot.fixed_prompt_tokens
    )
    assert snapshot.fixed_prompt_tokens <= snapshot.resolved_budget.s_budget
    # 非平凡：壳长贴边 s_budget（实测 ≈6440/6553），不是 4t 纸面 fit
    assert snapshot.fixed_prompt_tokens >= 6_000


@pytest.mark.asyncio
async def test_overlong_persona_tail_truncates_within_s_budget(
    tmp_path: Path,
    prompt_profiles: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """超 s_budget 且剩余空间 ≥ 200：尾截断 + EXPERT_PROMPT_TRUNCATED 事件。"""
    model = "expert-budget-truncate"
    register_model_spec(ModelSpec(model_id=model, context_window=24_576, max_output_tokens=100))
    root = tmp_path / "expert"
    body = "long-persona-" * 5000
    _write_agent(root, "writer-lead", body)
    deps = _deps(tmp_path, _expert(root, "writer", "experts", persona=body))
    tree = _tree()
    before = tree.header.model_dump()
    events = _capture_events(monkeypatch)

    with caplog.at_level(logging.WARNING):
        first = await _build(deps, tree, model=model)
        second = await _build(deps, tree, model=model)

    kept = first.prompt_inputs.expert_persona
    # 尾截断：保留前缀，长度严格介于 0 与原长之间
    assert 0 < len(kept) < len(body)
    assert kept.startswith("long-persona-")
    assert kept.endswith("…")
    assert estimate_tokens(kept) < estimate_tokens(body)
    assert body not in first.frozen_result.text
    assert kept in first.frozen_result.text
    # 缓存命中人格一致（键含 persona digest），直接复用、不再发事件
    assert second.prompt_inputs.expert_persona == kept
    assert second.frozen_result.text == first.frozen_result.text
    assert [code for code, _payload in events] == [ExpertErrorCode.EXPERT_PROMPT_TRUNCATED]
    payload = events[0][1]
    assert payload["session_id"] == "session-1"
    assert payload["expert_id"] == "writer"
    assert "truncated" in str(payload["detail"])
    assert f"s_budget={first.shell_snapshot.resolved_budget.s_budget}" in str(payload["detail"])
    # 原长入 estimated_tokens；threshold 为剩余空间（截断分支 ≥ 200），
    # 钉具体值防预算几何悄悄漂移（实测 available=s_budget−不可剔核=1458；
    # 2026-12-31 principles 扩裁决 +89t，1547→1458；可剔尾部
    # reference_sources=299t 不再计入人格占用，P1-A）。
    assert payload["estimated_tokens"] == estimate_tokens(body)
    assert payload["context_window"] == 24_576
    assert isinstance(payload["threshold"], float)
    assert payload["threshold"] == 1458
    assert tree.header.model_dump() == before
    snapshot = first.shell_snapshot
    # zone_complete 收口值 ≤ s_budget；fixed_prompt_tokens 仍等于实测壳长
    assert snapshot.resolved_budget.shell <= snapshot.resolved_budget.s_budget == 4915
    assert snapshot.fixed_prompt_tokens <= snapshot.resolved_budget.s_budget
    assert snapshot.fixed_prompt_tokens == sum(
        block.estimated_tokens for block in first.frozen_result.blocks
    )
    assert snapshot.resolved_budget.shell == min(
        snapshot.resolved_budget.s_budget, snapshot.fixed_prompt_tokens
    )
    assert "EXPERT_PROMPT_TRUNCATED" in caplog.text


@pytest.mark.asyncio
async def test_persona_in_threshold_gap_tail_truncates_not_whole_keep(
    tmp_path: Path,
    prompt_profiles: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """空洞区（s_budget < 壳含 persona 总量 < 0.5w）：必须尾截断，不得整段保留。

    w=20480 → s_budget=4096=0.2w；persona≈4500t 时首遍壳总量≈8155t 介于
    s_budget 与 0.5w=10240 之间。触发阈值若退回 0.5w，本场景总量 < 0.5w 会
    整段保留人格、0 事件——用例即红，故本用例钉住 s_budget 触发语义。
    """
    model = "expert-budget-gap"
    register_model_spec(ModelSpec(model_id=model, context_window=20_480, max_output_tokens=100))
    root = tmp_path / "expert"
    body = "专" * 5_000  # ≈4500t（CJK 0.90t/字符）
    _write_agent(root, "writer-lead", body)
    deps = _deps(tmp_path, _expert(root, "writer", "experts", persona=body))
    events = _capture_events(monkeypatch)

    result = await _build(deps, _tree(), model=model)

    kept = result.prompt_inputs.expert_persona
    # 尾截断：保留前缀，长度严格介于 0 与原长之间
    assert 0 < len(kept) < len(body)
    assert kept.startswith("专")
    assert kept.endswith("…")
    assert body not in result.frozen_result.text
    # 恰 1 个降级事件，detail 走 truncated 分支
    assert [code for code, _payload in events] == [ExpertErrorCode.EXPERT_PROMPT_TRUNCATED]
    payload = events[0][1]
    detail = str(payload["detail"])
    assert detail.startswith(f"truncated: expert persona {estimate_tokens(body)}t -> ")
    assert f"s_budget={result.shell_snapshot.resolved_budget.s_budget}" in detail
    # threshold = 剩余空间具体值（实测 available=4096−不可剔核=640，P1-A；
    # 2026-12-31 principles 扩裁决 +89t，729→640）
    assert payload["threshold"] == 640
    snapshot = result.shell_snapshot
    assert snapshot.resolved_budget.s_budget == 4096
    assert snapshot.fixed_prompt_tokens <= snapshot.resolved_budget.s_budget
    # 空洞几何：s_budget < 首遍壳总量（B+persona）< 0.5w
    first_pass_total = snapshot.fixed_prompt_tokens - estimate_tokens(kept) + estimate_tokens(body)
    assert 4_096 < first_pass_total < 20_480 // 2


@pytest.mark.asyncio
async def test_persona_cleared_when_remaining_space_below_floor(
    tmp_path: Path,
    prompt_profiles: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """剩余空间 < 200：人格清零并置降级占位，detail 含 "cleared"。"""
    model = "expert-budget-clear"
    register_model_spec(ModelSpec(model_id=model, context_window=10_000, max_output_tokens=100))
    root = tmp_path / "expert"
    body = "long-persona-" * 5000
    _write_agent(root, "writer-lead", body)
    deps = _deps(tmp_path, _expert(root, "writer", "experts", persona=body))
    tree = _tree()
    before = tree.header.model_dump()
    events = _capture_events(monkeypatch)
    # 不静默（P1-B）：捕获预算决策链，核超限必须真的记录
    # still_over_budget_non_truncatable，而不是只在注释里声称。
    from prismclaw.engine.compression.budget_orchestrator import BudgetOrchestrator

    trails: list = []
    real_apply = BudgetOrchestrator.apply_context_layout_budgets

    def _spy(self, layout, **kwargs):  # noqa: ANN001, ANN003
        result = real_apply(self, layout, **kwargs)
        trails.append(result.audit_trail)
        return result

    monkeypatch.setattr(BudgetOrchestrator, "apply_context_layout_budgets", _spy)

    with caplog.at_level(logging.WARNING):
        first = await _build(deps, tree, model=model)
        second = await _build(deps, tree, model=model)

    for result in (first, second):
        # 清零不再是空串：置占位文案，<expert_persona> 段保留并声明人格已省略
        assert result.prompt_inputs.expert_persona == _EXPERT_PERSONA_DEGRADED
        assert body not in result.frozen_result.text
        assert "Base identity" in result.frozen_result.text
        expert_blocks = [b for b in result.frozen_result.blocks if b.source == "expert"]
        assert len(expert_blocks) == 1
        assert _EXPERT_PERSONA_DEGRADED in expert_blocks[0].content
    assert tree.header.model_dump() == before
    # 降级事件只在壳构建（缓存未命中）时发一次
    assert [code for code, _payload in events] == [ExpertErrorCode.EXPERT_PROMPT_TRUNCATED]
    payload = events[0][1]
    assert "cleared" in str(payload["detail"])
    assert payload["estimated_tokens"] == estimate_tokens(body)
    assert payload["context_window"] == 10_000
    assert "EXPERT_PROMPT_TRUNCATED" in caplog.text
    snapshot = first.shell_snapshot
    assert snapshot.resolved_budget.s_budget == 2000
    # 真值：fixed_prompt_tokens = 尾裁后实测壳长，与 zone_complete 收口值同源
    # （不再 min() 封顶）。清零占位后核仍超 s_budget，如实入账 > s_budget，
    # 超限部分走 still_over_budget_non_truncatable 决策记录，不静默（P1-B）。
    assert snapshot.fixed_prompt_tokens == sum(
        block.estimated_tokens for block in first.frozen_result.blocks
    )
    assert snapshot.fixed_prompt_tokens == snapshot.resolved_budget.shell
    assert snapshot.fixed_prompt_tokens > snapshot.resolved_budget.s_budget
    assert any(
        decision.reason == "still_over_budget_non_truncatable"
        for trail in trails
        for decision in trail.decisions
    )


@pytest.mark.asyncio
async def test_persona_available_floor_boundary_200_vs_199(
    tmp_path: Path,
    prompt_profiles: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """地板边界：available 恰 200 走截断、恰 199 走清零（地板值改动会静默漂移）。

    几何锚定：人格 "专"*5000 时 K = core_cost − persona_tokens = 3456
    （gap 用例实测；2026-12-31 principles 扩裁决 +89t，3367→3456）；
    s_budget = available + K → 3656 / 3655，
    s_budget = 0.2 × context_window → window = 18_280 / 18_275。

    维护警示（给后来者）：K 与 window 是壳几何硬锚。改 PRINCIPLES/规则等
    核段文案导致壳几何漂移时，本用例两组数必须跟改——按新几何重测
    K = s_budget − 实测 available，再取 window = (available + K) × 5。
    """
    body = "专" * 5000
    for window, expected in ((18_280, "truncated"), (18_275, "cleared")):
        model = f"expert-floor-{window}"
        register_model_spec(ModelSpec(model_id=model, context_window=window, max_output_tokens=100))
        root = tmp_path / f"expert-{window}"
        _write_agent(root, "writer-lead", body)
        deps = _deps(tmp_path, _expert(root, "writer", "experts", persona=body))
        events = _capture_events(monkeypatch)

        result = await _build(deps, _tree(), model=model)

        assert [code for code, _payload in events] == [ExpertErrorCode.EXPERT_PROMPT_TRUNCATED]
        payload = events[0][1]
        assert str(payload["detail"]).startswith(f"{expected}:")
        if expected == "truncated":
            assert payload["threshold"] == 200
            assert result.prompt_inputs.expert_persona != _EXPERT_PERSONA_DEGRADED
        else:
            assert payload["threshold"] == 199
            assert result.prompt_inputs.expert_persona == _EXPERT_PERSONA_DEGRADED


def test_truncate_persona_layered_drops_examples_before_delivery_rules() -> None:
    """分层摘要：先裁示例/背景块，角色头与交付/工具规则保留（P1-A）。

    保头砍尾会把中段的交付/工具规则陪葬；分层先把示例/背景块整体撤掉，
    裁后仍超预算才退化为保头兜底。命中须标题锚定或整行标签——首行中部
    含关键词不得整块误撤（复验 ④-1 回归）。均匀文本退化旧行为。
    """
    from prismclaw.engine.execution.query.context_preparation import (
        _truncate_persona_layered,
    )

    blocks = [
        "你是资深律师。",
        "## 交付规范\n必须输出审阅意见书。",
        "## 工具规则\n检索用 legal_lookup。",
        "交付规则：示例见下文，必须输出意见书。",
        "历史版本交付规则：按现行法适用。",
        "## 示例\n" + "很长的示例内容……" * 50,
        "Example：\n" + "很长的英文示例……" * 50,
        "## 背景\n" + "很长的背景内容……" * 50,
    ]
    text = "\n\n".join(blocks)
    kept = _truncate_persona_layered(text, estimate_tokens(text) - 10)
    assert "你是资深律师" in kept
    assert "审阅意见书" in kept
    assert "legal_lookup" in kept
    # 首行中部命中关键词的交付/历史块不得被整块误撤
    assert "示例见下文" in kept
    assert "历史版本交付规则" in kept
    # 标题锚定 / 整行标签的示例、背景块整块先撤
    assert "示例内容" not in kept
    assert "英文示例" not in kept
    assert "背景内容" not in kept

    body = "long-persona-" * 5000
    fallback = _truncate_persona_layered(body, 500)
    assert fallback.startswith("long-persona-")
    assert fallback.endswith("…")


def test_available_skills_catalog_excludes_out_of_scope_expert_skill() -> None:
    """作用域外专家技能不进目录数据；专家包目录不随技能视图收窄。

    原 ``packages_section`` 的「技能计数 + 作用域过滤」契约已随 ``<packages>``
    删除（PR-3）：``<experts>`` 只列包名 + 中文定位，数据源是包元数据
    （渲染契约见 tests/engine/execution/test_experts_section.py）。本用例锁
    作用域过滤对技能名/目录数据仍然成立，且无包根的目录条目不臆造目录行。
    """
    entries = [
        SkillCatalogEntry(
            name=name,
            description=name,
            location="",
            instructions="",
            manifest=SkillManifest(name=name),
            expert_name=owner,
            expert_description=f"{owner} description",
        )
        for name, owner in (
            ("review", "legal-document"),
            ("draft", "legal-document"),
            ("secret", "contract-review"),
        )
    ]
    catalog = RuntimeCatalog(skill_entries=tuple(entries))
    view = derive_skill_view(
        Scope(kind="expert", owner="legal-document", tool_owners=frozenset({"legal-document"})),
        entries,
    )
    project_names, summaries = _build_available_skills_catalog(
        capability_catalog=catalog,
        view=view,
        workspace_path="/tmp",
        tool_summaries=[("skill_search", "search")],
    )

    # 作用域外（contract-review）技能被技能视图排除
    assert "contract-review" not in view.surface.by_owner
    assert "secret" not in {name for names in view.surface.by_owner.values() for name in names}
    # 专家包目录独立于技能视图：无包根的条目不臆造目录行
    assert summaries == ()
    assert project_names == ()
    # 空目录 → <experts> 整块静默
    assert (
        experts_section(
            PromptInputs(
                session_id="s",
                workspace_id="w",
                agent_id="a",
                marketplace_summaries=summaries,
            )
        )
        is None
    )
