"""完成准则：显式 target / 追加义务、本轮增量与当前任务证据评审。"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import pytest

from prismclaw.engine.execution.control.artifacts import ArtifactScanner
from prismclaw.engine.execution.control.completion import (
    CompletionContract,
    CompletionReviewer,
    Criterion,
    ReviewResult,
    build_completion_contract,
    build_review_record,
)
from prismclaw.engine.toolkit.office.discussion_delivery import REQUIRED_CHECKS
from prismclaw.schema.agent.task_runtime import (
    EvidenceRecord,
    TaskRuntimeState,
)
from prismclaw.schema.agent.task_types import TaskSpec
from tests.support import review_contract_json

RUN_ID = "run-1"
SESSION_ID = "s1"
TASK_ID = "s:t1"


@pytest.fixture(autouse=True)
def _available_discussion_renderer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.discussion_delivery.renderer_available",
        lambda: True,
    )


def _template_verification() -> dict[str, object]:
    return {
        "verifier": "discussion-sheet-v1",
        "status": "passed",
        "page_count": 1,
        "checks": [{"name": name, "status": "met"} for name in REQUIRED_CHECKS],
    }


def _spec(*, goal: str) -> TaskSpec:
    return TaskSpec(
        task_id=TASK_ID,
        session_id=SESSION_ID,
        goal=goal,
        attachment_refs=[],
        designated_skills=[],
        review_contract=None,
    )


def test_review_profile_suffix_becomes_artifact_criterion() -> None:
    from prismclaw.schema.agent.task_types import DeliveryContract

    review_contract = DeliveryContract(
        name="expert:review",
        profile_json=review_contract_json(suffix="_审查意见书.md"),
    )
    spec = _spec(goal="审查合同").model_copy(update={"review_contract": review_contract})
    contract = build_completion_contract(spec)
    assert contract is not None
    assert any(
        criterion.scope == "artifact_set" and criterion.target == "outbox/*/*_审查意见书.md"
        for criterion in contract.criteria
    )


def _evidence(
    *paths: str,
    status: str = "ok",
    run_id: str = RUN_ID,
    session_id: str = SESSION_ID,
    task_id: str = TASK_ID,
    content_sha256: str | None = None,
    verification: dict[str, object] | None = None,
) -> EvidenceRecord:
    return EvidenceRecord(
        evidence_id="ev-1",
        task_id=task_id,
        run_id=run_id,
        session_id=session_id,
        tool_name="write",
        status=status,
        wrote_paths=list(paths),
        content_sha256=content_sha256,
        verification=verification,
    )


def _reviewer(root: Path, **kwargs: object) -> CompletionReviewer:
    return CompletionReviewer(
        ArtifactScanner(root),
        session_root=root / "sessions" / SESSION_ID,
        **kwargs,
    )


def _written(root: Path, rel_path: str, content: str = "内容") -> EvidenceRecord:
    path = root / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return _evidence(rel_path)


def _evaluate(
    reviewer: CompletionReviewer,
    contract: CompletionContract | None,
    evidence: tuple[EvidenceRecord, ...] | list[EvidenceRecord] = (),
):
    return reviewer.evaluate(
        contract,
        evidence,
        run_id=RUN_ID,
        session_id=SESSION_ID,
        task_id=TASK_ID,
    )


def _runtime() -> TaskRuntimeState:
    return TaskRuntimeState(task_id=TASK_ID, session_id=SESSION_ID, state="executing")


# ── 契约构建分支测试 ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "goal",
    (
        "解释一下什么是 transformer",
        "怎么写测试？",
        "产出季度报告",
        "做一份 Word 文档",
        "好的",
    ),
)
def test_no_targets_without_explicit_declaration_returns_none(goal: str):
    """没有预检显式路径时，不用自然语言关键词猜测交付义务。"""
    assert build_completion_contract(_spec(goal=goal)) is None


# ── 评估集成测试 ──────────────────────────────────────────────────────────────


def test_artifact_candidates_reports_only_run_delta(tmp_path: Path):
    """outbox 增量的口径：run 启动前的历史产物不算，run 内新增/变更才算。"""
    from types import SimpleNamespace

    from prismclaw.engine.execution.loop.runtime import _artifact_candidates
    from prismclaw.infra.workspace_paths import ensure_session_layout

    session_root = ensure_session_layout(tmp_path, SESSION_ID)
    outbox = session_root / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    (outbox / "old.md").write_text("历史产物", encoding="utf-8")

    get_delta = _artifact_candidates(
        SimpleNamespace(
            request=SimpleNamespace(session_id=SESSION_ID),
            tool_workspace_path=tmp_path,
        )
    )
    assert get_delta is not None
    (outbox / "new.md").write_text("本次产物", encoding="utf-8")

    assert get_delta() == (str(outbox / "new.md"),)


def test_restore_completion_state_does_not_cross_task() -> None:
    from prismclaw.engine.execution.checkpoint.persistence import (
        CompletionSnapshot,
        RunSnapshot,
        RunState,
    )
    from prismclaw.engine.execution.loop.runtime import _restore_completion_state

    snapshot = RunSnapshot(
        run_state=RunState(session_id=SESSION_ID),
        completion=CompletionSnapshot(task_id="old-task", contract_resolved=True),
    )
    snapshot.active_context.task_id = "new-task"
    assert _restore_completion_state(snapshot, "new-task").contract_resolved is False
    assert _restore_completion_state(snapshot, "old-task").contract_resolved is True


def test_evidence_files_do_not_add_present_files_format_criteria(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from prismclaw.engine.execution.control.kernel import CompletionState
    from prismclaw.engine.execution.loop.tools import _append_declared_delivery_criteria
    from prismclaw.schema.content.content_types import RuntimeControlArtifact

    state = CompletionState(task_id="t1")
    reviewer = CompletionReviewer(
        ArtifactScanner(tmp_path), session_root=tmp_path / "sessions" / SESSION_ID
    )
    rt = SimpleNamespace(
        completion_state=state,
        completion_kernel=SimpleNamespace(reviewer=reviewer),
    )
    result = SimpleNamespace(
        runtime_control=RuntimeControlArtifact(
            evidence_files=(
                "sessions/s1/outbox/a/合同_审查意见书.md",
                "sessions/s1/outbox/a/合同_审阅批注版.pdf",
            )
        )
    )
    asyncio.run(_append_declared_delivery_criteria(rt, [result]))
    assert state.contract is None


def test_present_files_declaration_initializes_completion_contract(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from prismclaw.engine.execution.control.kernel import CompletionState
    from prismclaw.engine.execution.loop.tools import _append_declared_delivery_criteria
    from prismclaw.schema.content.content_types import RuntimeControlArtifact

    state = CompletionState(task_id="t1")
    reviewer = CompletionReviewer(
        ArtifactScanner(tmp_path), session_root=tmp_path / "sessions" / SESSION_ID
    )
    rt = SimpleNamespace(
        completion_state=state,
        completion_kernel=SimpleNamespace(reviewer=reviewer),
    )
    result = SimpleNamespace(
        runtime_control=RuntimeControlArtifact(declared_files=("sessions/s1/outbox/report.md",))
    )

    asyncio.run(_append_declared_delivery_criteria(rt, [result]))

    assert state.contract is not None
    assert [criterion.kind for criterion in state.contract.criteria] == [
        "file_exists",
        "file_nonempty",
    ]
    assert state.revision == 1


def test_recovery_artifact_candidates_include_same_task_prior_writes(tmp_path: Path):
    from types import SimpleNamespace

    from prismclaw.engine.execution.loop.runtime import _artifact_candidates
    from prismclaw.infra.workspace_paths import ensure_session_layout
    from prismclaw.schema.agent.task_runtime import EvidenceRecord

    session_root = ensure_session_layout(tmp_path, SESSION_ID)
    artifact = session_root / "outbox" / "audit_1" / "合同_审查意见书.md"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("已完成", encoding="utf-8")
    other = session_root / "outbox" / "audit_2" / "其他.md"
    other.parent.mkdir(parents=True)
    other.write_text("其他任务", encoding="utf-8")
    evidence = [
        EvidenceRecord(
            evidence_id="e1",
            task_id="t1",
            tool_name="submit_document_review",
            status="ok",
            wrote_paths=[f"sessions/{SESSION_ID}/outbox/audit_1/合同_审查意见书.md"],
        ),
        EvidenceRecord(
            evidence_id="e2",
            task_id="t2",
            tool_name="submit_document_review",
            status="ok",
            wrote_paths=[f"sessions/{SESSION_ID}/outbox/audit_2/其他.md"],
        ),
    ]
    get_delta = _artifact_candidates(
        SimpleNamespace(
            request=SimpleNamespace(session_id=SESSION_ID, confirmation_decision=None),
            tool_workspace_path=tmp_path,
            recovery=object(),
            initial_task_spec=SimpleNamespace(task_id="t1"),
            evidence_ledger=evidence,
        )
    )
    assert get_delta is not None
    assert str(artifact) in get_delta()
    assert str(other) not in get_delta()


def test_artifact_set_uses_run_delta_and_any_matching_passing_file(tmp_path: Path):
    """历史匹配文件不参与；本轮多个候选中任一合格即可。"""
    outbox = tmp_path / "sessions" / SESSION_ID / "outbox"
    outbox.mkdir(parents=True)
    old = outbox / "old.json"
    old.write_text('{"old": true}', encoding="utf-8")
    bad = outbox / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    good = outbox / "good.json"
    good.write_text('{"good": true}', encoding="utf-8")

    delta: list[str] = []
    reviewer = CompletionReviewer(
        ArtifactScanner(tmp_path),
        artifact_candidates=lambda: tuple(delta),
    )
    contract = CompletionContract(
        (Criterion("format_parsable", "outbox/*.json", scope="artifact_set"),)
    )

    # old.json 存在但不在本轮增量中，不能被拿来完成新义务。
    before_delta = _evaluate(reviewer, contract)
    assert not before_delta.accepted
    assert before_delta.gaps[0].status == "unmet"

    delta.extend((str(bad), str(good)))
    result = _evaluate(reviewer, contract)
    assert result.accepted
    assert result.outcomes[0].status == "met"


def test_present_files_can_declare_an_existing_artifact(tmp_path: Path):
    """present_files 是显式交付声明，不要求文件必须在本 run 新创建。"""
    (tmp_path / "out.md").write_text("已有交付物", encoding="utf-8")
    contract = CompletionContract(
        (
            Criterion("file_exists", "out.md"),
            Criterion("file_nonempty", "out.md"),
        )
    )

    result = _evaluate(_reviewer(tmp_path), contract)

    assert result.accepted


def test_artifact_set_still_requires_current_run_delta(tmp_path: Path):
    """合同要求“本轮产物”时，旧文件仍不能通过 artifact_set 冒充增量。"""
    outbox = tmp_path / "sessions" / SESSION_ID / "outbox"
    outbox.mkdir(parents=True)
    (outbox / "old.md").write_text("历史报告", encoding="utf-8")
    reviewer = CompletionReviewer(ArtifactScanner(tmp_path), artifact_candidates=lambda: ())
    contract = CompletionContract(
        (Criterion("file_exists", "outbox/*_审查意见书.md", scope="artifact_set"),)
    )

    result = _evaluate(reviewer, contract)

    assert not result.accepted


def test_empty_target_file_fails_nonempty_criterion(tmp_path: Path):
    contract = CompletionContract(
        (
            Criterion("file_exists", "out.md"),
            Criterion("file_nonempty", "out.md"),
        )
    )
    (tmp_path / "out.md").write_text("", encoding="utf-8")
    result = _evaluate(_reviewer(tmp_path), contract)
    statuses = [outcome.status for outcome in result.outcomes]
    assert statuses[0] == "met"
    assert statuses[1] == "unmet"


def test_nonempty_file_satisfies_nonempty_criterion(tmp_path: Path):
    contract = CompletionContract((Criterion("file_nonempty", "out.md"),))
    (tmp_path / "out.md").write_text("内容", encoding="utf-8")
    result = _evaluate(_reviewer(tmp_path), contract, [_evidence("out.md")])
    assert result.accepted


def test_corrupt_json_fails_parsable_criterion(tmp_path: Path):
    contract = CompletionContract((Criterion("format_parsable", "bad.json"),))
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    result = _evaluate(_reviewer(tmp_path), contract, [_evidence("bad.json")])
    assert result.outcomes[0].status == "unmet"
    assert result.outcomes[0].code == "format_unreadable"
    assert not result.accepted


def test_valid_json_satisfies_parsable_criterion(tmp_path: Path):
    contract = CompletionContract((Criterion("format_parsable", "ok.json"),))
    (tmp_path / "ok.json").write_text('{"a": 1}', encoding="utf-8")
    result = _evaluate(_reviewer(tmp_path), contract, [_evidence("ok.json")])
    assert result.accepted


def test_pdoc_is_utf8_markdown_and_satisfies_format_probe(tmp_path: Path):
    evidence = _written(
        tmp_path,
        f"sessions/{SESSION_ID}/outbox/legal-draft.pdoc",
        "# 答辩状\n\n事实与理由。\n",
    )
    contract = CompletionContract((Criterion("format_parsable", "outbox/legal-draft.pdoc"),))

    result = _evaluate(_reviewer(tmp_path), contract, [evidence])

    assert result.accepted


def test_utf8_probe_tolerates_multibyte_char_cut_at_read_boundary(tmp_path: Path):
    rel_path = f"sessions/{SESSION_ID}/outbox/中文方案.md"
    path = tmp_path / rel_path
    path.parent.mkdir(parents=True)
    # 8192 落在某个“中”字的三字节序列中间；完整文件是合法 UTF-8。
    path.write_text("a" * 8191 + "中" + "文剩余内容", encoding="utf-8")
    raw = path.read_bytes()
    with pytest.raises(UnicodeDecodeError):
        raw[:8192].decode("utf-8")
    assert raw[8191:8194] == "中".encode()

    contract = CompletionContract((Criterion("format_parsable", "outbox/中文方案.md"),))
    result = _evaluate(_reviewer(tmp_path), contract, [_evidence(rel_path)])

    assert result.accepted


def test_invalid_utf8_file_still_fails_parsable_criterion(tmp_path: Path):
    rel_path = f"sessions/{SESSION_ID}/outbox/broken.md"
    path = tmp_path / rel_path
    path.parent.mkdir(parents=True)
    path.write_bytes(b"valid text\n\xff\xfe invalid")
    contract = CompletionContract((Criterion("format_parsable", "outbox/broken.md"),))

    result = _evaluate(_reviewer(tmp_path), contract, [_evidence(rel_path)])

    assert result.outcomes[0].code == "format_unreadable"


def test_svg_and_tiff_have_real_format_probes(tmp_path: Path) -> None:
    from PIL import Image

    svg = tmp_path / "figure.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>',
        encoding="utf-8",
    )
    tiff = tmp_path / "figure.tiff"
    Image.new("RGB", (4, 4), color="white").save(tiff, format="TIFF")
    evidence = [_evidence("figure.svg"), _evidence("figure.tiff")]
    contract = CompletionContract(
        (
            Criterion("format_parsable", "figure.svg"),
            Criterion("format_parsable", "figure.tiff"),
        )
    )

    result = _evaluate(_reviewer(tmp_path), contract, evidence)

    assert result.accepted


def test_corrupt_svg_and_tiff_fail_format_probe(tmp_path: Path) -> None:
    (tmp_path / "broken.svg").write_text("<svg><not-closed>", encoding="utf-8")
    (tmp_path / "broken.tiff").write_bytes(b"not a tiff")
    contract = CompletionContract(
        (
            Criterion("format_parsable", "broken.svg"),
            Criterion("format_parsable", "broken.tiff"),
        )
    )

    result = _evaluate(_reviewer(tmp_path), contract)

    assert all(outcome.status == "unmet" for outcome in result.outcomes)
    assert all(outcome.code == "format_unreadable" for outcome in result.outcomes)


def test_zip_reproduction_bundle_has_real_format_probe(tmp_path: Path) -> None:
    import zipfile

    with zipfile.ZipFile(tmp_path / "bundle.zip", "w") as archive:
        archive.writestr("result.json", '{"ok": true}')
    contract = CompletionContract((Criterion("format_parsable", "bundle.zip"),))
    assert _evaluate(_reviewer(tmp_path), contract, [_evidence("bundle.zip")]).accepted

    (tmp_path / "broken.zip").write_bytes(b"not zip")
    broken = CompletionContract((Criterion("format_parsable", "broken.zip"),))
    outcome = _evaluate(_reviewer(tmp_path), broken, [_evidence("broken.zip")]).outcomes[0]
    assert outcome.status == "unmet"
    assert outcome.code == "format_unreadable"


def test_required_unknown_extension_blocks(tmp_path: Path):
    """必需格式没有结构探针时是 unverifiable，不是通过。"""
    contract = CompletionContract((Criterion("format_parsable", "data.bin"),))
    (tmp_path / "data.bin").write_bytes(b"\x00\x01")
    result = _evaluate(_reviewer(tmp_path), contract, [_evidence("data.bin")])
    assert result.outcomes[0].status == "unverifiable"
    assert result.outcomes[0].code == "verification_unavailable"
    assert result.gaps == result.outcomes
    assert result.accepted is False


def test_current_run_template_receipt_is_accepted(tmp_path: Path):
    rel_path = f"sessions/{SESSION_ID}/outbox/report.docx"
    path = tmp_path / rel_path
    path.parent.mkdir(parents=True)
    path.write_bytes(b"current report")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    contract = CompletionContract(
        (Criterion("template_verified", "outbox/report.docx", verifier="discussion-sheet-v1"),)
    )
    receipt = _evidence(
        rel_path,
        content_sha256=digest,
        verification=_template_verification(),
    )

    result = _evaluate(_reviewer(tmp_path), contract, [receipt])
    assert result.accepted
    assert result.outcomes[0].evidence_ids == ("ev-1",)


@pytest.mark.parametrize(
    "identity",
    (
        {"run_id": "run-old"},
        {"run_id": ""},
        {"session_id": "s-old"},
        {"task_id": "s:old-task"},
    ),
)
def test_cross_run_or_historical_template_evidence_is_ignored(
    tmp_path: Path, identity: dict[str, str]
):
    """其他 run/session/task 及无归属历史回执不能满足当前评审。"""
    rel_path = f"sessions/{SESSION_ID}/outbox/report.docx"
    path = tmp_path / rel_path
    path.parent.mkdir(parents=True)
    path.write_bytes(b"current report")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    contract = CompletionContract(
        (Criterion("template_verified", "outbox/report.docx", verifier="discussion-sheet-v1"),)
    )
    receipt = _evidence(
        rel_path,
        **identity,
        content_sha256=digest,
        verification=_template_verification(),
    )

    result = _evaluate(_reviewer(tmp_path), contract, [receipt])
    assert result.outcomes[0].status == "unverifiable"
    assert not result.accepted


def test_template_receipt_requires_matching_verifier_and_named_checks(tmp_path: Path):
    rel_path = f"sessions/{SESSION_ID}/outbox/report.docx"
    path = tmp_path / rel_path
    path.parent.mkdir(parents=True)
    path.write_bytes(b"current report")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    contract = CompletionContract(
        (Criterion("template_verified", "outbox/report.docx", verifier="discussion-sheet-v1"),)
    )

    complete = _template_verification()
    missing_checks = {**complete, "checks": complete["checks"][:-1]}
    failed_check = {
        **complete,
        "checks": [
            {**check, "status": "failed"} if check["name"] == "one_page" else check
            for check in complete["checks"]
        ],
    }
    invalid_receipts = (
        None,
        {"verifier": "wrong-v1", "checks": [{"name": "structure", "status": "met"}]},
        {**complete, "checks": []},
        {**complete, "checks": [{"status": "met"}]},
        {**complete, "status": "failed"},
        {**complete, "page_count": 2},
        missing_checks,
        failed_check,
        {**complete, "checks": [*complete["checks"], {"name": "fake", "status": "met"}]},
    )
    for verification in invalid_receipts:
        receipt = _evidence(rel_path, content_sha256=digest, verification=verification)
        assert not _evaluate(_reviewer(tmp_path), contract, [receipt]).accepted


def test_prior_write_exception_does_not_relax_current_run_template_receipt(
    tmp_path: Path,
):
    rel_path = f"sessions/{SESSION_ID}/outbox/report.docx"
    path = tmp_path / rel_path
    path.parent.mkdir(parents=True)
    path.write_bytes(b"current report")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    contract = CompletionContract(
        (Criterion("template_verified", "outbox/report.docx", verifier="discussion-sheet-v1"),)
    )
    old_receipt = _evidence(
        rel_path,
        run_id="run-old",
        content_sha256=digest,
        verification=_template_verification(),
    )
    reviewer = CompletionReviewer(ArtifactScanner(tmp_path), allow_prior_task_writes=True)

    result = _evaluate(reviewer, contract, [old_receipt])

    assert not result.accepted


def test_unresolvable_exact_path_does_not_fall_back_to_raw_stat(tmp_path: Path):
    outside = tmp_path.parent / "outside-report.docx"
    outside.write_bytes(b"outside")
    contract = CompletionContract((Criterion("file_exists", "../outside-report.docx"),))

    result = _evaluate(_reviewer(tmp_path), contract)

    assert not result.accepted
    assert result.outcomes[0].status == "unverifiable"


def test_artifact_set_receipt_cannot_transfer_between_identical_files(tmp_path: Path):
    first = f"sessions/{SESSION_ID}/outbox/audit_1/report.docx"
    second = f"sessions/{SESSION_ID}/outbox/audit_2/report.docx"
    for rel_path in (first, second):
        path = tmp_path / rel_path
        path.parent.mkdir(parents=True)
        path.write_bytes(b"identical report")
    digest = hashlib.sha256((tmp_path / first).read_bytes()).hexdigest()
    criterion = Criterion(
        "template_verified",
        "outbox/*/report.docx",
        scope="artifact_set",
        verifier="discussion-sheet-v1",
    )
    receipt = _evidence(
        first,
        content_sha256=digest,
        verification=_template_verification(),
    )
    reviewer = _reviewer(tmp_path, artifact_candidates=lambda: [str(tmp_path / second)])

    result = _evaluate(reviewer, CompletionContract((criterion,)), [receipt])

    assert not result.accepted


def test_unknown_template_verifier_has_no_implicit_acceptance() -> None:
    from prismclaw.engine.execution.delivery.verifiers import (
        ReceiptContext,
        receipt_valid,
        renderer_available,
    )

    context = ReceiptContext(report_path=Path("report.md"), task_spec=None)
    assert not receipt_valid("unknown-template-v1", {"status": "passed"}, context)
    assert not renderer_available("unknown-template-v1")
    assert not receipt_valid(None, {"status": "passed"}, context)


def test_symlinked_workspace_root_does_not_reject_absolute_evidence(tmp_path: Path):
    real_root = tmp_path / "real"
    link_root = tmp_path / "link"
    real_root.mkdir()
    link_root.symlink_to(real_root, target_is_directory=True)
    target = real_root / "sessions" / SESSION_ID / "outbox" / "report.docx"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"report")
    criterion = Criterion("file_exists", str(target))

    result = _evaluate(
        CompletionReviewer(ArtifactScanner(link_root)),
        CompletionContract((criterion,)),
    )

    assert result.accepted


def test_review_record_maps_every_criterion_status(tmp_path: Path):
    (tmp_path / "out.md").write_text("内容", encoding="utf-8")
    contract = CompletionContract(
        (
            Criterion("file_exists", "out.md"),
            Criterion("file_nonempty", "out.md"),
            Criterion("format_parsable", "out.md"),
        )
    )
    accepted = build_review_record(
        task_runtime=_runtime(),
        result=_evaluate(_reviewer(tmp_path), contract),
        source_user_entry_id="user-entry-1",
    )
    assert accepted.source_user_entry_id == "user-entry-1"
    assert accepted.verdict == "complete"
    assert len(accepted.acceptance_evaluation) == 3
    assert [entry.status for entry in accepted.acceptance_evaluation] == ["met", "met", "met"]
    assert all(entry.note is None for entry in accepted.acceptance_evaluation)


def test_review_record_marks_unmet_and_unknown_with_criterion_notes(tmp_path: Path):
    (tmp_path / "data.bin").write_bytes(b"\x00\x01")
    contract = CompletionContract(
        (
            Criterion("format_parsable", "data.bin"),
            Criterion("file_exists", "missing.md"),
        )
    )
    record = build_review_record(
        task_runtime=_runtime(),
        result=_evaluate(_reviewer(tmp_path), contract, [_evidence("data.bin")]),
    )
    assert record.verdict == "repair"
    assert [entry.status for entry in record.acceptance_evaluation] == ["unknown", "unmet"]
    assert "无法完成必需验收：data.bin" in record.acceptance_evaluation[0].note
    assert "缺少产物：missing.md" in record.acceptance_evaluation[1].note
    assert record.terminal_reason is None


def test_early_termination_review_is_not_recorded_as_complete() -> None:
    record = build_review_record(
        task_runtime=_runtime(),
        result=ReviewResult(()),
        decision_verdict="TERMINATE",
        terminal_reason="budget_iterations",
    )
    assert record.verdict == "terminated"
    assert record.decision_verdict == "TERMINATE"
    assert record.terminal_reason == "budget_iterations"
    assert "不作为完成受理" in record.reason


def test_blocked_no_progress_reason_contains_specific_gaps(tmp_path: Path) -> None:
    contract = CompletionContract((Criterion("file_exists", "missing.docx"),))
    record = build_review_record(
        task_runtime=_runtime(),
        result=_evaluate(_reviewer(tmp_path), contract),
        source_user_entry_id="user-entry-1",
        decision_verdict="TERMINATE",
        terminal_reason="blocked_no_progress",
    )

    assert record.verdict == "blocked"
    assert record.source_user_entry_id == "user-entry-1"
    assert record.reason == "交付物未通过验收：缺少产物：missing.docx"
    assert record.acceptance_evaluation[0].note == "缺少产物：missing.docx"


def test_member_wait_termination_review_is_blocked() -> None:
    record = build_review_record(
        task_runtime=_runtime(),
        result=ReviewResult(()),
        decision_verdict="TERMINATE",
        terminal_reason="needs_user_input",
    )
    assert record.verdict == "blocked"
    assert record.terminal_reason == "needs_user_input"
