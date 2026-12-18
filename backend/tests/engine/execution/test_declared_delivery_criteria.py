"""present_files 动态义务与显式完成契约的合并边界。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
from prismclaw.engine.execution.control.artifacts import ArtifactScanner
from prismclaw.engine.execution.control.completion import (
    CompletionContract,
    CompletionReviewer,
    Criterion,
    ReviewResult,
)
from prismclaw.engine.execution.control.kernel import CompletionState
from prismclaw.engine.execution.loop.tools import (
    _append_declared_delivery_criteria,
    _outbox_write_reason,
)
from prismclaw.engine.execution.skills.runtime import SkillRuntime
from prismclaw.engine.toolkit.builtin.skill_activate import ActivateSkillTool
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.agent.domains import SkillSource
from prismclaw.schema.agent.task_runtime import EvidenceRecord
from prismclaw.schema.agent.task_types import DeliveryContract
from prismclaw.schema.content.content_types import RuntimeControlArtifact
from prismclaw.schema.services.skills import SkillManifest
from tests.support import review_contract_json, review_contract_profile

RUN_ID = "run-1"
SESSION_ID = "s1"
TASK_ID = "s:t1"
OUTBOX = f"sessions/{SESSION_ID}/outbox"


def _result(*paths: str) -> SimpleNamespace:
    return SimpleNamespace(
        runtime_control=RuntimeControlArtifact(declared_files=paths),
    )


def _append(
    state: CompletionState,
    *results: SimpleNamespace,
    root: Path,
) -> None:
    reviewer = CompletionReviewer(
        ArtifactScanner(root), session_root=root / "sessions" / SESSION_ID
    )
    rt = SimpleNamespace(
        completion_state=state,
        completion_kernel=SimpleNamespace(reviewer=reviewer),
    )
    asyncio.run(_append_declared_delivery_criteria(rt, list(results)))


def _write(root: Path, rel_path: str, content: bytes = b"nonempty") -> None:
    target = root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)


def _evidence(path: str) -> EvidenceRecord:
    return EvidenceRecord(
        evidence_id="ev-1",
        task_id=TASK_ID,
        run_id=RUN_ID,
        session_id=SESSION_ID,
        tool_name="write",
        status="ok",
        wrote_paths=[path],
    )


def _review(
    root: Path,
    contract: CompletionContract | None,
    evidence: tuple[EvidenceRecord, ...] = (),
) -> ReviewResult:
    reviewer = CompletionReviewer(ArtifactScanner(root))
    return reviewer.evaluate(
        contract,
        evidence,
        run_id=RUN_ID,
        session_id=SESSION_ID,
        task_id=TASK_ID,
    )


def _outcomes(result: ReviewResult) -> dict[Criterion, object]:
    return {outcome.criterion: outcome for outcome in result.outcomes}


@pytest.mark.parametrize(
    "filename",
    ("figure.svg", "figure.tiff", "bundle.zip", "custom.unknown"),
)
def test_present_files_nonempty_auxiliary_or_unknown_has_no_format_criterion(
    tmp_path: Path, filename: str
) -> None:
    path = f"{OUTBOX}/{filename}"
    _write(tmp_path, path, b"auxiliary bytes")
    state = CompletionState(task_id=TASK_ID)

    _append(state, _result(path), root=tmp_path)

    assert state.contract is not None
    assert [criterion.kind for criterion in state.contract.criteria] == [
        "file_exists",
        "file_nonempty",
    ]
    result = _review(tmp_path, state.contract, (_evidence(path),))
    assert result.accepted, result.describe()


def test_present_files_missing_and_empty_remain_unmet(tmp_path: Path) -> None:
    missing = f"{OUTBOX}/missing.svg"
    empty = f"{OUTBOX}/empty.zip"
    _write(tmp_path, empty, b"")
    state = CompletionState(task_id=TASK_ID)

    _append(state, _result(missing, empty), root=tmp_path)

    assert state.contract is not None
    result = _review(tmp_path, state.contract, (_evidence(empty),))
    outcomes = _outcomes(result)
    missing_exists = outcomes[Criterion("file_exists", missing)]
    missing_nonempty = outcomes[Criterion("file_nonempty", missing)]
    empty_exists = outcomes[Criterion("file_exists", empty)]
    empty_nonempty = outcomes[Criterion("file_nonempty", empty)]
    assert (missing_exists.status, missing_exists.code) == ("unmet", "file_missing")
    assert (missing_nonempty.status, missing_nonempty.code) == ("unmet", "file_empty")
    assert empty_exists.status == "met"
    assert (empty_nonempty.status, empty_nonempty.code) == ("unmet", "file_empty")
    assert not any(criterion.kind == "format_parsable" for criterion in state.contract.criteria)


def test_explicit_format_criterion_remains_required_and_unverifiable(tmp_path: Path) -> None:
    path = f"{OUTBOX}/custom.bin"
    _write(tmp_path, path)
    format_criterion = Criterion("format_parsable", path)
    state = CompletionState(
        task_id=TASK_ID,
        contract=CompletionContract((format_criterion,)),
    )

    _append(state, _result(path), root=tmp_path)

    assert state.contract is not None
    assert state.contract.criteria[0] == format_criterion
    result = _review(tmp_path, state.contract, (_evidence(path),))
    outcome = _outcomes(result)[format_criterion]
    assert (outcome.status, outcome.code) == ("unverifiable", "verification_unavailable")
    assert not result.accepted


def _review_contract() -> DeliveryContract:
    return DeliveryContract(
        name="expert:review",
        profile_json=review_contract_json(suffix="_report.md"),
    )


def test_same_qid_with_changed_profile_cannot_rebind(tmp_path: Path) -> None:
    state = CompletionState(task_id=TASK_ID, review_contract=_review_contract())
    changed_profile = review_contract_profile(suffix="_changed.md")
    changed = _review_contract().model_copy(update={"profile_json": json.dumps(changed_profile)})
    result = SimpleNamespace(runtime_control=RuntimeControlArtifact(review_contract=changed))

    with pytest.raises(RuntimeError, match="review_engine_binding_immutable"):
        _append(state, result, root=tmp_path)


def test_skill_contract_is_shared_with_outbox_write_gate(tmp_path: Path) -> None:
    state = CompletionState(task_id=TASK_ID)
    result = SimpleNamespace(
        runtime_control=RuntimeControlArtifact(review_contract=_review_contract())
    )

    _append(state, result, root=tmp_path)
    _append(state, result, root=tmp_path)

    assert state.review_contract is not None
    assert state.review_contract.name == "expert:review"
    assert state.revision == 1
    assert state.contract is not None
    assert [criterion.kind for criterion in state.contract.criteria] == [
        "file_exists",
        "template_verified",
    ]


@pytest.mark.asyncio
async def test_real_activate_skill_result_updates_criteria_and_write_gate(
    tmp_path: Path,
) -> None:
    skill_file = tmp_path / "review-delivery" / "SKILL.md"
    skill_file.parent.mkdir()
    skill_file.write_text(
        "---\nname: review-delivery\nallowed_tools: [submit_document_review]\n---\n",
        encoding="utf-8",
    )
    (skill_file.parent / "review_profile.json").write_text(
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
                    "disclaimer": "说明",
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
    entry = SkillCatalogEntry(
        name="review-delivery",
        description="review delivery",
        location=str(skill_file),
        instructions="",
        manifest=SkillManifest(
            name="review-delivery",
            body="body",
            source=SkillSource.BUNDLED,
            allowed_tools=["submit_document_review"],
            file_path=str(skill_file),
        ),
    )
    catalog = RuntimeCatalog(skill_entries=(entry,))
    tool = ActivateSkillTool(skill_runtime=SkillRuntime(capability_catalog=catalog))
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        session_id=SESSION_ID,
        capability_catalog=catalog,
    )
    activated = await tool.execute({"skill_name": "review-delivery"}, context)
    assert not activated.is_error

    state = CompletionState(task_id=TASK_ID)
    reviewer = CompletionReviewer(
        ArtifactScanner(tmp_path), session_root=tmp_path / "sessions" / SESSION_ID
    )
    rt = SimpleNamespace(
        completion_state=state,
        completion_kernel=SimpleNamespace(reviewer=reviewer),
        request=SimpleNamespace(session_id=SESSION_ID),
        tool_workspace_path=tmp_path,
        tool_ctx=None,
    )

    await _append_declared_delivery_criteria(rt, [activated])
    assert state.review_contract is not None
    assert state.review_contract.name == "review-delivery"
    assert state.contract is not None
    assert len(state.contract.criteria) == 2
    assert state.revision == 1
    reason = _outbox_write_reason(rt, "write", {"file_path": "outbox/report.md"})
    assert reason is not None and "submit_document_review" in reason

    await _append_declared_delivery_criteria(rt, [activated])
    assert state.revision == 1
    assert state.contract is not None and len(state.contract.criteria) == 2


@pytest.mark.asyncio
async def test_runtime_activate_returns_error_for_broken_review_profile(
    tmp_path: Path,
) -> None:
    skill_file = tmp_path / "broken-review" / "SKILL.md"
    skill_file.parent.mkdir()
    skill_file.write_text(
        "---\nname: broken-review\nallowed_tools: [submit_document_review]\n---\nbody\n",
        encoding="utf-8",
    )
    (skill_file.parent / "review_profile.json").write_text("{}", encoding="utf-8")
    manifest = SkillManifest(
        name="broken-review",
        body="body",
        source=SkillSource.BUNDLED,
        allowed_tools=["submit_document_review"],
        file_path=str(skill_file),
    )
    entry = SkillCatalogEntry(
        name=manifest.name,
        description="broken review",
        location=str(skill_file),
        instructions="",
        manifest=manifest,
    )
    catalog = RuntimeCatalog(skill_entries=(entry,))
    tool = ActivateSkillTool(skill_runtime=SkillRuntime(capability_catalog=catalog))
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        session_id=SESSION_ID,
        capability_catalog=catalog,
    )

    result = await tool.execute({"skill_name": "broken-review"}, context)

    assert result.is_error
    assert result.metadata["error_code"].startswith("invalid_review_profile:")
    assert result.runtime_control is None


def test_exact_path_aliases_form_one_physical_obligation(tmp_path: Path) -> None:
    workspace = tmp_path.resolve()
    relative = f"{OUTBOX}/report.md"
    aliases = (
        str(workspace / relative),
        "outbox/report.md",
        relative,
    )
    reviewer = CompletionReviewer(
        ArtifactScanner(workspace), session_root=workspace / "sessions" / SESSION_ID
    )
    existing = CompletionContract((Criterion("file_exists", aliases[0]),))

    merged, added = reviewer.merge_criteria(
        existing,
        (
            Criterion("file_exists", aliases[1]),
            Criterion("file_exists", aliases[2]),
            Criterion("file_nonempty", aliases[2]),
        ),
    )

    assert added == 1
    assert [(item.kind, item.target) for item in merged.criteria] == [
        ("file_exists", aliases[0]),
        ("file_nonempty", aliases[2]),
    ]
    invalid, invalid_added = reviewer.merge_criteria(
        None, (Criterion("file_exists", "../outside.md"),)
    )
    assert invalid_added == 1
    assert invalid.criteria[0].target == "../outside.md"

    other_session = Criterion("file_exists", "sessions/s2/outbox/report.md")
    distinct, distinct_added = reviewer.merge_criteria(
        None, (Criterion("file_exists", aliases[2]), other_session)
    )
    assert distinct_added == 2
    assert len(distinct.criteria) == 2


def test_multiple_files_deduplicate_within_batch_and_merge_across_turns(tmp_path: Path) -> None:
    first = f"{OUTBOX}/first.svg"
    second = f"{OUTBOX}/second.tiff"
    third = f"{OUTBOX}/third.zip"
    state = CompletionState(task_id=TASK_ID)

    _append(state, _result(first, first, second), _result(second), root=tmp_path)

    assert state.contract is not None
    assert [(criterion.kind, criterion.target) for criterion in state.contract.criteria] == [
        ("file_exists", first),
        ("file_nonempty", first),
        ("file_exists", second),
        ("file_nonempty", second),
    ]
    assert state.revision == 1
    first_contract = state.contract

    _append(state, _result(second, third), _result(third, third), root=tmp_path)

    assert state.contract is not None
    assert len(state.contract.criteria) == 6
    assert state.contract.criteria[:4] == first_contract.criteria
    assert state.contract.criteria[4:] == (
        Criterion("file_exists", third),
        Criterion("file_nonempty", third),
    )
    assert state.revision == 2
    second_contract = state.contract

    _append(state, _result(first, second, third), root=tmp_path)

    assert state.contract is second_contract
    assert state.revision == 2
