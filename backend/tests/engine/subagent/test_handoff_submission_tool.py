from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from prismclaw.engine.subagent.core._loop_mixin import LoopMixin
from prismclaw.engine.subagent.definition.manifest import AgentManifest
from prismclaw.engine.subagent.tool import SubAgentTool
from prismclaw.engine.toolkit.handoff_submission import SubmitHandoffTool
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.content.content_types import SubagentEnvelopeArtifact, TextBlock, ToolResult
from prismclaw.schema.content.subagent import SubagentResultEnvelope


def _package(tmp_path: Path) -> Path:
    root = tmp_path / "expert"
    references = root / "references"
    references.mkdir(parents=True)
    (references / "handoff-schema.json").write_text(
        json.dumps(
            {
                "type": "object",
                "required": ["schema_version", "status", "stage", "workflow"],
                "properties": {
                    "schema_version": {"const": "1.0"},
                    "status": {"type": "string"},
                    "stage": {"type": "string"},
                    "workflow": {"type": "string"},
                },
            }
        ),
        encoding="utf-8",
    )
    return root


def _context(tmp_path: Path, root: Path) -> ToolContext:
    return ToolContext(
        workspace_id="w1",
        workspace_path=tmp_path,
        session_id="parent#sub:child",
        request_id="root-run",
        session_scope=SimpleNamespace(expert=SimpleNamespace(root_path=root)),  # type: ignore[arg-type]
    )


def _handoff(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "schema_version": "1.0",
        "status": "partial",
        "stage": "intake",
        "workflow": "W2",
    }
    data.update(overrides)
    return data


@pytest.mark.asyncio
async def test_accepts_valid_handoff_and_breaks_after_result(tmp_path: Path) -> None:
    root = _package(tmp_path)
    context = _context(tmp_path, root)
    tool = SubmitHandoffTool()

    result = await tool.execute(
        {
            "_call_id": "submit-1",
            "summary": "missing delivery evidence",
            "handoff": _handoff(),
            "artifact_refs": [],
        },
        context,
    )

    assert result.is_error is False
    assert context.should_break_after_results is True
    state = context.handoff_submission_state
    assert state["attempts"] == 1
    assert state["accepted"]["handoff"]["stage"] == "intake"
    assert state["accepted"]["handoff_id"].startswith("H-SUBMIT-")
    assert (tmp_path / "sessions/parent-sub-child/outbox").is_dir()
    handoff_files = list(
        (tmp_path / "sessions/parent-sub-child/handoffs").glob("*.json")
    )
    assert len(handoff_files) == 1

    replay = await tool.execute(
        {
            "_call_id": "submit-1",
            "summary": "missing delivery evidence",
            "handoff": _handoff(),
        },
        context,
    )
    assert replay.is_error is False
    assert context.handoff_submission_state["attempts"] == 1


@pytest.mark.asyncio
async def test_invalid_handoff_allows_one_correction_then_stops(tmp_path: Path) -> None:
    root = _package(tmp_path)
    context = _context(tmp_path, root)
    tool = SubmitHandoffTool()

    first = await tool.execute(
        {
            "_call_id": "submit-bad-1",
            "summary": "bad",
            "handoff": {"stage": "intake"},
        },
        context,
    )
    assert first.is_error is True
    assert context.should_break_after_results is False
    assert context.handoff_submission_state["attempts"] == 1
    assert (
        context.handoff_submission_state["last_attempt"]["handoff"]["stage"]
        == "intake"
    )

    second = await tool.execute(
        {
            "_call_id": "submit-bad-2",
            "summary": "still bad",
            "handoff": {"stage": "intake"},
        },
        context,
    )
    assert second.is_error is True
    assert context.should_break_after_results is True
    state = context.handoff_submission_state
    assert state["attempts"] == 2
    assert state["terminal"] == "rejected"
    assert "$.status" in second.content[0].text
    assert "$.workflow" in second.content[0].text


@pytest.mark.asyncio
async def test_missing_declared_artifact_is_rejected(tmp_path: Path) -> None:
    root = _package(tmp_path)
    context = _context(tmp_path, root)
    tool = SubmitHandoffTool()

    result = await tool.execute(
        {
            "_call_id": "submit-missing-artifact",
            "summary": "done",
            "handoff": _handoff(),
            "artifact_refs": ["outbox/report.json"],
        },
        context,
    )

    assert result.is_error is True
    assert context.should_break_after_results is False
    assert "artifact_validation: missing" in result.content[0].text
    assert context.handoff_submission_state["attempts"] == 1


@pytest.mark.asyncio
async def test_second_call_id_after_acceptance_does_not_overwrite(tmp_path: Path) -> None:
    root = _package(tmp_path)
    context = _context(tmp_path, root)
    tool = SubmitHandoffTool()
    args = {"summary": "first", "handoff": _handoff()}

    await tool.execute({"_call_id": "submit-first", **args}, context)
    second = await tool.execute(
        {"_call_id": "submit-second", **args, "summary": "second"},
        context,
    )

    assert second.is_error is True
    assert context.handoff_submission_state["attempts"] == 1
    assert context.handoff_submission_state["accepted"]["summary"] == "first"


@pytest.mark.asyncio
async def test_aggregate_marks_accepted_submission_without_runtime_refill(tmp_path: Path) -> None:
    root = _package(tmp_path)
    handoff = _handoff()
    envelope = SubagentResultEnvelope(summary="short", handoff=handoff)
    tool_result = ToolResult(
        tool_call_id="child-call",
        content=[TextBlock(text=envelope.model_dump_json())],
        subagent_envelope=SubagentEnvelopeArtifact(
            agent_name="intake-counsel",
            child_session_id="parent#sub:child",
            task_id="pt:child",
            submission_status="accepted",
            handoff_id="H-SUBMIT-1",
            result_envelope=envelope,
        ),
    )
    raw = {
        "agent_name": "intake-counsel",
        "task": "intake only",
        "outcome": "break_flag",
        "tool_result": tool_result,
    }
    tool = SimpleNamespace(
        capability_catalog=SimpleNamespace(
            get_agent_entry=lambda _name: SimpleNamespace(expert_root=root)
        )
    )

    aggregated = SubAgentTool._aggregate_results(
        tool,  # type: ignore[arg-type]
        [raw],
        "parent-call",
        context=_context(tmp_path, root),
    )

    assert aggregated.is_error is False
    assert aggregated.subagent_envelope is not None
    assert aggregated.subagent_envelope.handoff_validation is not None
    assert aggregated.subagent_envelope.handoff_validation["status"] == "valid"
    assert aggregated.subagent_envelope.submission_status == "accepted"
    assert aggregated.subagent_envelope.handoff_id == "H-SUBMIT-1"
    assert aggregated.subagent_envelope.results == []
    assert any(
        "submission_status: accepted" in getattr(block, "text", "")
        for block in aggregated.content
    )
    assert any(
        "handoff_validation: valid" in getattr(block, "text", "")
        for block in aggregated.content
    )


@pytest.mark.asyncio
async def test_accepted_result_does_not_repeat_task_goal_or_full_evidence_quotes(
    tmp_path: Path,
) -> None:
    from prismclaw.schema.content.subagent import EvidenceRef

    root = _package(tmp_path)
    handoff = {
        **_handoff(),
        "task_id": "pt:member-1",
        "task_goal": "review deadlines " + "DETAIL" * 200,
    }
    envelope = SubagentResultEnvelope(
        summary="short",
        handoff=handoff,
        evidence=[
            EvidenceRef(
                source_type="file",
                source_path="project/fixtures/notice.md",
                quoted_text="ORIGINAL-FULL-FILE-TEXT" * 100,
            )
        ],
        runtime_fills=["task_goal"],
    )
    tool_result = ToolResult(
        tool_call_id="child-call",
        content=[TextBlock(text=envelope.model_dump_json())],
        subagent_envelope=SubagentEnvelopeArtifact(
            agent_name="procedure-counsel",
            child_session_id="parent#sub:child",
            outcome="break_flag",
            submission_status="accepted",
            handoff_id="H-SUBMIT-1",
            result_envelope=envelope,
        ),
    )
    raw = {
        "agent_name": "procedure-counsel",
        "task": "review deadlines",
        "outcome": "break_flag",
        "tool_result": tool_result,
    }
    tool = SimpleNamespace(
        capability_catalog=SimpleNamespace(
            get_agent_entry=lambda _name: SimpleNamespace(expert_root=root)
        )
    )

    aggregated = SubAgentTool._aggregate_results(
        tool,  # type: ignore[arg-type]
        [raw],
        "parent-call",
        context=_context(tmp_path, root),
    )

    assert aggregated.is_error is False
    result_envelope = aggregated.subagent_envelope.result_envelope
    assert result_envelope is not None
    assert "full task goal retained in submission record" in (
        result_envelope.handoff["task_goal"]
    )
    assert "pt:member-1" in result_envelope.handoff["task_goal"]
    assert result_envelope.evidence[0].quoted_text == ""
    serialized = aggregated.content[0].text
    assert "DETAILDETAIL" not in serialized
    assert "ORIGINAL-FULL-FILE-TEXT" not in serialized


@pytest.mark.asyncio
async def test_unavailable_artifact_validation_blocks_submission(tmp_path: Path) -> None:
    root = _package(tmp_path)
    context = _context(tmp_path, root)
    context.session_id = ""
    result = await SubmitHandoffTool().execute(
        {
            "_call_id": "submit-unavailable-artifact",
            "summary": "done",
            "handoff": _handoff(),
            "artifact_refs": ["outbox/report.json"],
        },
        context,
    )

    assert result.is_error is True
    assert "artifact_validation: unavailable" in result.content[0].text
    assert context.handoff_submission_state["accepted"] is None


def test_verified_child_artifacts_are_exported_to_parent_evidence(tmp_path: Path) -> None:
    root = _package(tmp_path)
    outbox = tmp_path / "sessions/parent-sub-child/outbox"
    outbox.mkdir(parents=True)
    (outbox / "report.json").write_text("{}", encoding="utf-8")
    envelope = SubagentResultEnvelope(
        summary="done",
        handoff=_handoff(),
        artifact_refs=["outbox/report.json"],
    )
    raw = {
        "agent_name": "procedure-counsel",
        "outcome": "break_flag",
        "tool_result": ToolResult(
            tool_call_id="child-call",
            content=[TextBlock(text=envelope.model_dump_json())],
            subagent_envelope=SubagentEnvelopeArtifact(
                agent_name="procedure-counsel",
                child_session_id="parent#sub:child",
                submission_status="accepted",
                result_envelope=envelope,
            ),
        ),
    }
    tool = SimpleNamespace(
        capability_catalog=SimpleNamespace(
            get_agent_entry=lambda _name: SimpleNamespace(expert_root=root)
        )
    )

    aggregated = SubAgentTool._aggregate_results(
        tool,  # type: ignore[arg-type]
        [raw],
        "parent-call",
        context=_context(tmp_path, root),
    )

    assert aggregated.runtime_control is not None
    assert aggregated.runtime_control.evidence_files == (
        "sessions/parent-sub-child/outbox/report.json",
    )


def test_unsubmitted_legacy_handoff_is_readable_but_counted_as_failure(tmp_path: Path) -> None:
    root = _package(tmp_path)
    envelope = SubagentResultEnvelope(
        summary="unsupported final JSON",
        handoff=_handoff(),
    )
    tool_result = ToolResult(
        tool_call_id="child-call",
        content=[TextBlock(text=envelope.model_dump_json())],
        is_error=True,
        subagent_envelope=SubagentEnvelopeArtifact(
            agent_name="procedure-counsel",
            outcome="delivery_incomplete",
            submission_status="not_submitted",
            result_envelope=envelope,
        ),
    )
    raw = {
        "agent_name": "procedure-counsel",
        "task": "deadline review",
        "outcome": "delivery_incomplete",
        "tool_result": tool_result,
    }
    tool = SimpleNamespace(
        capability_catalog=SimpleNamespace(
            get_agent_entry=lambda _name: SimpleNamespace(expert_root=root)
        )
    )

    item = SubAgentTool._result_item(raw, expert_root=root)
    aggregated = SubAgentTool._aggregate_results(
        tool,  # type: ignore[arg-type]
        [raw],
        "parent-call",
        context=_context(tmp_path, root),
    )

    assert item.submission_status == "not_submitted"
    assert item.handoff_validation["status"] == "valid"
    assert item.error == "delivery_incomplete"
    assert aggregated.is_error is True
    assert any(
        "submission_status: not_submitted" in getattr(block, "text", "")
        for block in aggregated.content
    )


def test_legacy_text_handoff_is_not_promoted_to_accepted(tmp_path: Path) -> None:
    root = _package(tmp_path)
    envelope = SubagentResultEnvelope(summary="old", handoff=_handoff())
    raw = {
        "agent_name": "intake-counsel",
        "outcome": "success",
        "tool_result": ToolResult(
            tool_call_id="child-call",
            content=[TextBlock(text=envelope.model_dump_json())],
            subagent_envelope=SubagentEnvelopeArtifact(result_envelope=envelope),
        ),
    }

    item = SubAgentTool._result_item(raw, expert_root=root)

    assert item.submission_status == "legacy_parsed"
    assert item.error is None
    assert item.handoff_validation["status"] == "valid"


@pytest.mark.asyncio
async def test_commercial_schema_accepts_real_submission_without_unknown_retry_count(
    tmp_path: Path,
) -> None:
    root = (
        Path(__file__).parents[3]
        / ".prismclaw/experts/commercial-dispute-team"
    )
    context = _context(tmp_path, root)
    context.subagent_name = "commercial-dispute-team-procedure-counsel"
    context.session_scope = SimpleNamespace(
        owner="commercial-dispute-team",
        expert=SimpleNamespace(
            root_path=root,
            # 与生产 ExpertManifest 一致：没有 team_info；成员在 agents 中，
            # 且 AgentManifest.name 已带专家包前缀。
            manifest=SimpleNamespace(),
            agents=[
                SimpleNamespace(name="commercial-dispute-team-case-counsel"),
                SimpleNamespace(name="commercial-dispute-team-procedure-counsel"),
            ],
        ),
        lead_agent="dispute-lead",
    )
    from dataclasses import replace

    context.task_runtime.task_runtime = replace(
        context.task_runtime.task_runtime,
        parallel_task_id="pt:member-1",
    )
    context.handoff_task_goal = "核查仲裁答辩与保全期限"

    result = await SubmitHandoffTool().execute(
        {
            "_call_id": "commercial-submit-1",
            "summary": "期限结论与缺口",
            "handoff": {
                "from_agent": "commercial-dispute-team-procedure-counsel",
                "status": "partial",
                "workflow": "procedure-deadline-control",
                "stage": "response_deadline_review",
                "execution": {
                    "retrieval_status": "not_attempted",
                    "missing_facts_or_files": ["完整仲裁规则"],
                },
                "stage_payload": {"deadlines_summary": []},
            },
            "artifact_refs": [],
        },
        context,
    )

    assert result.is_error is False, result.content[0].text
    accepted = context.handoff_submission_state["accepted"]
    assert accepted["handoff"]["from_agent"] == "procedure-counsel"
    assert accepted["handoff"]["agent_id"] == "procedure-counsel"
    assert "from_agent" in accepted["runtime_fills"]
    assert "agent_id" in accepted["runtime_fills"]
    assert accepted["handoff"]["task_id"] == "pt:member-1"
    assert accepted["handoff"]["execution"]["member_status"] == "completed"
    assert "retry_count" not in accepted["handoff"]["execution"]


@pytest.mark.asyncio
async def test_real_commercial_package_resolves_qualified_runtime_member_id() -> None:
    from prismclaw.assembly.experts.agent_manifest_loader import (
        DefaultExpertAgentLoader,
    )
    from prismclaw.engine.experts.loading._declarative_load import (
        _load_declarative_expert,
    )
    from prismclaw.engine.experts.registry.identity import EXPERT_SOURCE, ExpertID
    from prismclaw.engine.toolkit.handoff_submission import _resolve_member_id

    root = (
        Path(__file__).parents[3]
        / ".prismclaw/experts/commercial-dispute-team"
    ).resolve()
    package, errors = await _load_declarative_expert(
        ExpertID(name=root.name, source=EXPERT_SOURCE),
        root,
        agent_loader=DefaultExpertAgentLoader(),
        data_base_dir=None,
        dialect="zh",
    )
    assert package is not None
    assert errors == []
    assert not hasattr(package.manifest, "team_info")
    context = ToolContext(
        workspace_id="w1",
        workspace_path=root,
        session_id="parent#sub:child",
        subagent_name="commercial-dispute-team-procedure-counsel",
        session_scope=SimpleNamespace(
            owner=package.name,
            lead_agent="dispute-lead",
            expert=package,
        ),
    )

    assert _resolve_member_id(context) == "procedure-counsel"


@pytest.mark.asyncio
async def test_lifecycle_keeps_raw_evidence_and_partial_reason_for_accepted_submission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prismclaw.engine.subagent.core import _lifecycle_mixin
    from prismclaw.engine.subagent.core._result_types import (
        SettledSubagentToolSurface,
    )
    from prismclaw.engine.subagent.core.instance import AgentInstance
    from prismclaw.engine.subagent.definition.manifest import AgentManifest
    from prismclaw.schema.config.config import SubAgentConfig

    root = _package(tmp_path)
    parent = _context(tmp_path, root)
    manifest = AgentManifest(
        name="procedure-counsel",
        description="procedure",
        model="test-model",
        handoffSubmission=True,
        timeoutSeconds=30,
    )
    instance = AgentInstance(
        run_id="run:child-1",
        manifest=manifest,
        parent_ctx=parent,
        tool_registry=SimpleNamespace(list_for_llm=lambda _names: []),  # type: ignore[arg-type]
        llm_client=SimpleNamespace(),
        settings=SubAgentConfig(default_timeout_seconds=30),
        default_model="test-model",
    )
    parent.handoff_submission_state = {
        "attempts": 1,
        "accepted": {
            "handoff_id": "H-SUBMIT-1",
            "summary": "partial result",
            "handoff": _handoff(),
            "artifact_refs": [],
            "partial_reason": "missing original notice",
            "runtime_fills": [],
        },
        "terminal": "accepted",
        "call_ids": ["submit-1"],
        "last_attempt": None,
    }

    async def fake_loop(*_args: object, **_kwargs: object) -> tuple[str, int, dict[str, int]]:
        return "break_flag", 1, {"input_tokens": 1, "output_tokens": 1}

    monkeypatch.setattr(_lifecycle_mixin, "run_subagent_turn_loop", fake_loop)
    monkeypatch.setattr(
        instance,
        "_settle_tool_surface",
        lambda **_kwargs: SettledSubagentToolSurface((), ()),
    )

    result = await instance.run("review deadlines", call_id="child-call")

    envelope = result.tool_result.subagent_envelope.result_envelope
    assert envelope is not None
    assert envelope.partial_reason == "missing original notice"
    assert envelope.projection is None


@pytest.mark.asyncio
async def test_lifecycle_preserves_non_success_legacy_handoff_without_accepting_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prismclaw.engine.subagent.core import _lifecycle_mixin
    from prismclaw.engine.subagent.core._result_types import (
        SettledSubagentToolSurface,
    )
    from prismclaw.engine.subagent.core.instance import AgentInstance
    from prismclaw.engine.subagent.definition.manifest import AgentManifest
    from prismclaw.schema.config.config import SubAgentConfig

    root = _package(tmp_path)
    parent = _context(tmp_path, root)
    parent.handoff_submission_required = True
    manifest = AgentManifest(
        name="procedure-counsel",
        description="procedure",
        model="test-model",
        handoffSubmission=True,
        timeoutSeconds=30,
    )
    instance = AgentInstance(
        run_id="run:child-1",
        manifest=manifest,
        parent_ctx=parent,
        tool_registry=SimpleNamespace(list_for_llm=lambda _names: []),  # type: ignore[arg-type]
        llm_client=SimpleNamespace(),
        settings=SubAgentConfig(default_timeout_seconds=30),
        default_model="test-model",
    )

    async def fake_loop(
        *_args: object,
        messages: list[dict[str, object]],
        **_kwargs: object,
    ) -> tuple[str, int, dict[str, int]]:
        messages.append(
            {
                "role": "assistant",
                "content": SubagentResultEnvelope(
                    summary="unsupported but parseable",
                    handoff=_handoff(),
                ).model_dump_json(),
            }
        )
        return "delivery_incomplete", 1, {"input_tokens": 1, "output_tokens": 1}

    monkeypatch.setattr(_lifecycle_mixin, "run_subagent_turn_loop", fake_loop)
    monkeypatch.setattr(
        instance,
        "_settle_tool_surface",
        lambda **_kwargs: SettledSubagentToolSurface((), ()),
    )

    result = await instance.run("review deadlines", call_id="child-call")

    assert result.outcome == "delivery_incomplete"
    assert result.tool_result.is_error is True
    artifact = result.tool_result.subagent_envelope
    assert artifact is not None
    assert artifact.submission_status == "not_submitted"
    assert artifact.result_envelope is not None
    assert artifact.result_envelope.handoff is not None

    item = SubAgentTool._result_item(
        {
            "agent_name": "procedure-counsel",
            "task": "review deadlines",
            "outcome": result.outcome,
            "tool_result": result.tool_result,
        },
        expert_root=root,
    )
    assert item.handoff_validation["status"] == "valid"
    assert item.submission_status == "not_submitted"
    assert item.error == "delivery_incomplete"


class _AuditTool:
    """Minimal governance-compatible tool stand-in for surface settlement."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.description = f"stub {name}"
        self.parameters = {"type": "object", "properties": {}}
        self.side_effect = False
        self.tool_class = "read"
        self.effect_class = "local_mutation"
        self.visibility_scope = "main_only"
        self.read_only_allowed = True


class _AuditRegistry:
    def __init__(self, names: tuple[str, ...]) -> None:
        self._tools = {name: _AuditTool(name) for name in names}

    def get(self, name: str) -> _AuditTool | None:
        return self._tools.get(name)

    def names(self) -> set[str]:
        return set(self._tools)

    def list_for_llm(self, allowed_names: set[str] | None = None) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in self._tools.values()
            if allowed_names is None or tool.name in allowed_names
        ]

    def list_tools(
        self,
        allowed_names: set[str] | None = None,
        subagent_depth: int = 0,
    ) -> list[_AuditTool]:
        return list(self._tools.values())


class _SurfaceHarness(LoopMixin):
    def __init__(self, tools: _AuditRegistry, manifest: AgentManifest) -> None:
        self._tools = tools
        self._manifest = manifest


@pytest.mark.asyncio
async def test_real_team_member_handoff_flag_reaches_visible_tool_surface() -> None:
    """真实团队成员开启 handoffSubmission 后，submit_handoff 必须可见且可调用。

    r12 中成员全部 ``not_submitted``，而该状态只有 ``handoff_submission_required``
    为真时才产生，因此这里把「manifest 开关 → 工具面放行」整条链路钉死，
    避免以后退化时把原因误判成模型行为。
    """
    from prismclaw.assembly.experts.agent_manifest_loader import (
        DefaultExpertAgentLoader,
    )
    from prismclaw.engine.experts.loading._declarative_load import (
        _load_declarative_expert,
    )
    from prismclaw.engine.experts.registry.identity import EXPERT_SOURCE, ExpertID
    from prismclaw.engine.subagent.definition.manifest import AgentManifest

    package_root = (
        Path(__file__).parents[3] / ".prismclaw/experts/legal-team"
    ).resolve()
    package, errors = await _load_declarative_expert(
        ExpertID(name=package_root.name, source=EXPERT_SOURCE),
        package_root,
        agent_loader=DefaultExpertAgentLoader(),
        data_base_dir=None,
        dialect="zh",
    )
    assert package is not None
    assert errors == []
    agents = {agent.name: agent for agent in package.agents}
    member = agents["contract-counsel"]
    lead = agents["legal-team-lead"]
    assert isinstance(member, AgentManifest) and member.handoff_submission_enabled is True
    assert isinstance(lead, AgentManifest) and lead.handoff_submission_enabled is False

    tools = _AuditRegistry(("read", "submit_handoff"))
    # 工具面由作用域裁决，成员作用域就是派发时用的那一个，不另造桩。
    from prismclaw.engine.experts.scope import build_dispatch_scope

    member_scope = build_dispatch_scope(
        owner=package.name,
        expert_type="team",
        lead_agent=lead.name,
        member=True,
    )
    for manifest, expected in ((member, True), (lead, False)):
        sub_ctx = ToolContext(
            workspace_id="w1",
            workspace_path=package_root,
            session_id="parent#sub:child",
            session_scope=member_scope,
        )
        settled = _SurfaceHarness(tools, manifest)._settle_tool_surface(sub_ctx=sub_ctx)
        assert ("submit_handoff" in settled.visible_tool_names) is expected
        assert ("submit_handoff" in settled.callable_tool_names) is expected
        assert sub_ctx.handoff_submission_required is expected


def test_child_tool_audit_records_missing_submission(tmp_path: Path) -> None:
    """成员没调用 submit_handoff 时，审计文件必须如实记录，不能只留最终文本。"""
    from prismclaw.engine.subagent.core._lifecycle_mixin import _record_child_tool_audit
    from prismclaw.infra.workspace_paths import session_dir_in

    sub_ctx = ToolContext(
        workspace_id="w1",
        workspace_path=tmp_path,
        session_id="subagent:parent:ag:1:s:2",
    )
    messages = [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "tc1",
                    "type": "function",
                    "function": {"name": "read", "arguments": "{}"},
                }
            ],
        }
    ]
    _record_child_tool_audit(
        sub_ctx,
        messages,
        run_id="run:child",
        agent_name="contract-counsel",
        submission_status="not_submitted",
        submission_required=True,
        attempt_count=0,
        final_text="我将调用 <function=submit_handoff> 提交",
    )

    path = (
        session_dir_in(tmp_path, "subagent:parent:ag:1:s:2")
        / "tool_results"
        / "tool_calls.json"
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["tool_calls"] == ["read"]
    assert payload["submit_handoff_called"] is False
    assert payload["submit_handoff_in_text"] is True
    assert payload["handoff_submission_status"] == "not_submitted"
    assert payload["handoff_submission_attempts"] == 0
