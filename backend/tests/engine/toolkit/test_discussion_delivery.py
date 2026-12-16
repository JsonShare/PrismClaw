"""C2/C3：讨论单验收、发布原子性与完成回执。"""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from prismclaw.engine.document.export.model import ExportDocument
from prismclaw.engine.execution.control.artifacts import ArtifactScanner
from prismclaw.engine.execution.control.completion import (
    CompletionContract,
    CompletionReviewer,
    Criterion,
)
from prismclaw.engine.execution.control.kernel import CompletionState
from prismclaw.engine.toolkit.office import discussion_delivery as delivery_mod
from prismclaw.engine.toolkit.office.discussion_delivery import (
    REQUIRED_CHECKS,
    DiscussionVerification,
)
from prismclaw.engine.toolkit.office.discussion_sheet import (
    NOTES_END_LABEL,
    Candidate,
    DiscussionSheetInput,
    build_export_document,
    parse_discussion_sheet,
)
from prismclaw.engine.toolkit.office.submit_discussion_sheet import (
    FILENAME,
    SubmitDiscussionSheetTool,
    _append_exact_criteria,
    _generate_and_verify,
)
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.agent.task_runtime import EvidenceRecord


def _payload() -> dict[str, Any]:
    return {
        "case_summary": [{"topic": "chief_complaint", "status": "reported", "text": "发热三天"}],
        "candidates": [
            {
                "name": "感染性疾病",
                "supporting_clues": "发热与咳嗽",
                "evidence_gaps": "缺少病原学",
                "next_tests": "复核检验",
            }
        ],
    }


@pytest.fixture(autouse=True)
def _renderer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(delivery_mod, "renderer_available", lambda: True)


def _row(index: int, candidate: Candidate) -> list[str]:
    return [
        f"{index}. {candidate.name}",
        candidate.supporting_clues,
        candidate.evidence_gaps,
        candidate.next_tests,
    ]


def _structure(
    data: DiscussionSheetInput,
) -> tuple[str, list[list[list[str]]]]:
    return (
        f"讨论意见 {NOTES_END_LABEL}",
        [
            [
                ["候选病因", "支持线索", "证据缺口", "下一步检查"],
                *[_row(index, candidate) for index, candidate in enumerate(data.candidates, 1)],
            ],
            [[""], [""], [""]],
        ],
    )


def _docx(
    tmp_path: Path,
) -> tuple[Path, ExportDocument, DiscussionSheetInput]:
    data = parse_discussion_sheet(_payload())
    document = build_export_document(data)
    path = tmp_path / "discussion.docx"
    path.write_bytes(b"generated docx")
    return path, document, data


def _mock_pdf_layout(
    monkeypatch: pytest.MonkeyPatch,
    data: DiscussionSheetInput,
    *,
    cells: tuple[str, ...] | None = None,
    notes_ok: bool = True,
) -> None:
    monkeypatch.setattr(delivery_mod, "convert", lambda *args, **kwargs: b"%pdf")
    monkeypatch.setattr(
        delivery_mod,
        "_pdf_layout",
        lambda pdf, row, anchors: (
            1,
            cells if cells is not None else tuple(_row(row, data.candidates[-1])),
            notes_ok,
        ),
    )


def test_valid_coordinate_layout_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, document, data = _docx(tmp_path)
    monkeypatch.setattr("prismclaw.engine.document.export.verify.verify_docx", lambda *args: None)
    monkeypatch.setattr(delivery_mod, "_document_text", lambda path: _structure(data))
    _mock_pdf_layout(monkeypatch, data)

    result = delivery_mod.verify_discussion_delivery(docx_path=path, document=document, data=data)

    assert result.status == "passed"
    assert result.page_count == 1


def test_forged_text_outside_last_row_cells_cannot_satisfy_coordinate_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, document, data = _docx(tmp_path)
    monkeypatch.setattr("prismclaw.engine.document.export.verify.verify_docx", lambda *args: None)
    monkeypatch.setattr(delivery_mod, "_document_text", lambda path: _structure(data))
    _mock_pdf_layout(
        monkeypatch,
        data,
        cells=("1. 感染性疾病", "", "", ""),
    )

    result = delivery_mod.verify_discussion_delivery(docx_path=path, document=document, data=data)

    assert result.status == "failed"
    assert any(
        check["name"] == "pdf_last_candidate" and check["status"] == "failed"
        for check in result.checks
    )


def test_missing_renderer_is_unverifiable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, document, data = _docx(tmp_path)

    monkeypatch.setattr("prismclaw.engine.document.export.verify.verify_docx", lambda *args: None)
    monkeypatch.setattr(delivery_mod, "_document_text", lambda path: _structure(data))
    monkeypatch.setattr(
        delivery_mod,
        "convert",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            delivery_mod.ConvertError("missing", kind="missing")
        ),
    )

    result = delivery_mod.verify_discussion_delivery(docx_path=path, document=document, data=data)

    assert result.status == "unverifiable"
    assert result.as_metadata()["verifier"] == "discussion-sheet-v1"


def test_multipage_pdf_fails_and_is_not_publishable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, document, data = _docx(tmp_path)
    monkeypatch.setattr("prismclaw.engine.document.export.verify.verify_docx", lambda *args: None)
    monkeypatch.setattr(delivery_mod, "_document_text", lambda path: _structure(data))
    monkeypatch.setattr(delivery_mod, "convert", lambda *args, **kwargs: b"%pdf")
    monkeypatch.setattr(delivery_mod, "_pdf_layout", lambda *args: (2, None, False))

    result = delivery_mod.verify_discussion_delivery(docx_path=path, document=document, data=data)

    assert result.status == "failed"
    assert result.page_count == 2
    assert any(
        check["name"] == "one_page" and check["status"] == "failed" for check in result.checks
    )


def test_missing_soffice_is_unverifiable_before_any_structure_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, document, data = _docx(tmp_path)
    monkeypatch.setattr(delivery_mod, "renderer_available", lambda: False)

    result = delivery_mod.verify_discussion_delivery(docx_path=path, document=document, data=data)

    assert result.status == "unverifiable"
    assert result.detail == "pdf_missing"


def test_missing_candidate_table_returns_failed_not_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, document, data = _docx(tmp_path)
    monkeypatch.setattr("prismclaw.engine.document.export.verify.verify_docx", lambda *args: None)
    monkeypatch.setattr(delivery_mod, "_document_text", lambda path: ("讨论意见", []))

    result = delivery_mod.verify_discussion_delivery(docx_path=path, document=document, data=data)

    assert result.status == "failed"
    assert {check["name"] for check in result.checks if check["status"] == "failed"} >= {
        "candidate_headers",
        "candidate_rows",
        "writable_notes",
        "last_candidate",
    }


def test_pdf_with_only_name_and_heading_is_clipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, document, data = _docx(tmp_path)
    monkeypatch.setattr("prismclaw.engine.document.export.verify.verify_docx", lambda *args: None)
    monkeypatch.setattr(delivery_mod, "_document_text", lambda path: _structure(data))
    monkeypatch.setattr(delivery_mod, "convert", lambda *args, **kwargs: b"%pdf")
    monkeypatch.setattr(delivery_mod, "_pdf_layout", lambda *args: (1, None, False))

    result = delivery_mod.verify_discussion_delivery(docx_path=path, document=document, data=data)

    assert result.status == "failed"
    assert {check["name"] for check in result.checks if check["status"] == "failed"} >= {
        "pdf_last_candidate",
        "pdf_notes",
    }


def test_pdf_cannot_use_previous_identical_row_for_last_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _payload()
    payload["candidates"].append(dict(payload["candidates"][0]))
    data = parse_discussion_sheet(payload)
    document = build_export_document(data)
    path = tmp_path / "discussion.docx"
    path.write_bytes(b"generated")
    monkeypatch.setattr("prismclaw.engine.document.export.verify.verify_docx", lambda *args: None)
    monkeypatch.setattr(delivery_mod, "_document_text", lambda path: _structure(data))
    monkeypatch.setattr(delivery_mod, "convert", lambda *args, **kwargs: b"%pdf")
    monkeypatch.setattr(delivery_mod, "_pdf_layout", lambda *args: (1, None, False))

    result = delivery_mod.verify_discussion_delivery(docx_path=path, document=document, data=data)

    assert result.status == "failed"
    assert any(
        check["name"] == "pdf_last_candidate" and check["status"] == "failed"
        for check in result.checks
    )


def test_pdf_missing_notes_end_cannot_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, document, data = _docx(tmp_path)
    monkeypatch.setattr("prismclaw.engine.document.export.verify.verify_docx", lambda *args: None)
    monkeypatch.setattr(delivery_mod, "_document_text", lambda path: _structure(data))
    monkeypatch.setattr(delivery_mod, "convert", lambda *args, **kwargs: b"%pdf")
    monkeypatch.setattr(
        delivery_mod,
        "_pdf_layout",
        lambda pdf, row, anchors: (1, tuple(_row(row, data.candidates[-1])), False),
    )

    result = delivery_mod.verify_discussion_delivery(docx_path=path, document=document, data=data)

    assert result.status == "failed"
    assert {check["name"] for check in result.checks if check["status"] == "failed"} >= {
        "pdf_notes",
    }


@pytest.mark.asyncio
async def test_published_hash_failure_says_published_without_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    accepted = DiscussionVerification(
        "passed",
        tuple({"name": name, "status": "met"} for name in REQUIRED_CHECKS),
        page_count=1,
    )

    def verify(
        *,
        docx_path: Path,
        **kwargs: object,
    ) -> DiscussionVerification:
        docx_path.write_bytes(b"complete verified document")
        return accepted

    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.compile_document",
        lambda *args: (),
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.OfficeCLI", _NoopCLI
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.run_batches",
        lambda *args: None,
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.verify_discussion_delivery",
        verify,
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.hash_file_sha256",
        lambda path: (_ for _ in ()).throw(OSError("injected hash failure")),
    )
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        session_id="s1",
        request_id="run-hash",
        completion_state=CompletionState(),
    )

    result = await SubmitDiscussionSheetTool().execute(
        {"_call_id": "c-hash", **_payload()}, context
    )

    assert result.is_error
    text = "".join(block.text for block in result.content)
    assert "文件已发布" in text
    assert "未发布文件" not in text
    published = list((tmp_path / "sessions" / "s1" / "outbox").rglob(FILENAME))
    assert len(published) == 1
    assert published[0].read_bytes() == b"complete verified document"
    assert result.runtime_control is not None
    assert result.runtime_control.evidence_files == (published[0].relative_to(tmp_path).as_posix(),)


@pytest.mark.asyncio
async def test_published_file_without_completion_state_is_not_reported_as_unpublished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    accepted = DiscussionVerification(
        "passed",
        tuple({"name": name, "status": "met"} for name in REQUIRED_CHECKS),
        page_count=1,
    )

    def verify(
        *,
        docx_path: Path,
        **kwargs: object,
    ) -> DiscussionVerification:
        docx_path.write_bytes(b"complete verified document")
        return accepted

    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.compile_document",
        lambda *args: (),
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.OfficeCLI", _NoopCLI
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.run_batches",
        lambda *args: None,
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.verify_discussion_delivery",
        verify,
    )
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        session_id="s1",
        request_id="run-no-state",
        completion_state=None,
    )

    result = await SubmitDiscussionSheetTool().execute(
        {"_call_id": "c-no-state", **_payload()}, context
    )

    assert result.is_error
    text = "".join(block.text for block in result.content)
    assert "文件已发布" in text and "完成义务登记失败" in text
    assert "未发布文件" not in text
    assert len(list((tmp_path / "sessions" / "s1" / "outbox").rglob(FILENAME))) == 1


@pytest.mark.asyncio
async def test_successful_execution_forms_current_run_template_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    accepted = DiscussionVerification(
        "passed",
        tuple({"name": name, "status": "met"} for name in REQUIRED_CHECKS),
        page_count=1,
    )

    def verify(
        *,
        docx_path: Path,
        **kwargs: object,
    ) -> DiscussionVerification:
        docx_path.write_bytes(b"complete verified document")
        return accepted

    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.compile_document",
        lambda *args: (),
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.OfficeCLI", _NoopCLI
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.run_batches",
        lambda *args: None,
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.verify_discussion_delivery",
        verify,
    )
    reviewer = CompletionReviewer(
        ArtifactScanner(tmp_path), session_root=tmp_path / "sessions" / "s1"
    )
    state = CompletionState(task_id="t1")
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        session_id="s1",
        request_id="run-1",
        task_id="t1",
        completion_state=state,
        completion_reviewer=reviewer,
    )

    result = await SubmitDiscussionSheetTool().execute(
        {"_call_id": "c-success", **_payload()}, context
    )

    assert not result.is_error
    assert result.runtime_control is not None
    assert len(result.runtime_control.evidence_files) == 1
    target = result.runtime_control.evidence_files[0]
    assert state.contract is not None and len(state.contract.criteria) == 3
    from prismclaw.engine.execution.control.evidence import record_tool_evidence

    record = record_tool_evidence(
        task_id="t1",
        run_id="run-1",
        session_id="s1",
        call=SimpleNamespace(name="submit_discussion_sheet"),
        result=result,
        before={},
        after={},
        workspace_root=str(tmp_path),
        resolved_paths={},
    )
    assert record.wrote_paths == [target]
    assert record.content_sha256 == hashlib.sha256((tmp_path / target).read_bytes()).hexdigest()
    from prismclaw.engine.execution.delivery import verifiers as registry

    validator, _ = registry._VERIFIERS["discussion-sheet-v1"]
    monkeypatch.setitem(registry._VERIFIERS, "discussion-sheet-v1", (validator, lambda: True))
    review = reviewer.evaluate(
        state.contract, [record], run_id="run-1", session_id="s1", task_id="t1"
    )
    assert review.accepted, review.describe()


@pytest.mark.asyncio
async def test_subagent_cannot_publish_without_main_evidence_ledger(
    tmp_path: Path,
) -> None:
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        session_id="s1",
        subagent_depth=1,
        completion_state=CompletionState(),
    )

    result = await SubmitDiscussionSheetTool().execute(
        {"_call_id": "c-child", **_payload()}, context
    )

    assert result.is_error
    assert "仅对主执行入口开放" in "".join(block.text for block in result.content)
    assert not (tmp_path / "sessions").exists()


@pytest.mark.asyncio
async def test_validation_failure_publishes_nothing(tmp_path: Path) -> None:
    state = CompletionState()
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        session_id="s1",
        request_id="run-1",
        completion_state=state,
    )
    result = await SubmitDiscussionSheetTool().execute(
        {"_call_id": "c1", "candidates": []}, context
    )

    assert result.is_error
    assert not (tmp_path / "sessions" / "s1" / "outbox").exists()
    assert state.contract is None


def test_exact_criteria_are_applied_once_per_physical_path_alias(tmp_path: Path) -> None:
    state = CompletionState()
    reviewer = CompletionReviewer(
        ArtifactScanner(tmp_path), session_root=tmp_path / "sessions" / "s1"
    )
    context = SimpleNamespace(completion_state=state, completion_reviewer=reviewer)
    target = "sessions/s1/outbox/job/病例讨论单.docx"

    _append_exact_criteria(context, target)
    revision = state.revision
    assert state.contract is not None
    assert len(state.contract.criteria) == 3
    assert state.contract.criteria[-1] == Criterion(
        "template_verified", target, scope="exact_file", verifier="discussion-sheet-v1"
    )
    alias = str(tmp_path / target)
    _append_exact_criteria(context, alias)
    assert len(state.contract.criteria) == 3
    assert state.revision == revision


def test_receipt_requires_hash_path_run_and_verifier(tmp_path: Path) -> None:
    target = tmp_path / "sessions" / "s1" / "outbox" / "job" / "病例讨论单.docx"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"docx")
    rel = target.relative_to(tmp_path).as_posix()
    criterion = Criterion(
        "template_verified", rel, scope="exact_file", verifier="discussion-sheet-v1"
    )
    reviewer = CompletionReviewer(
        ArtifactScanner(tmp_path), session_root=tmp_path / "sessions" / "s1"
    )

    def receipt(**overrides: object) -> EvidenceRecord:
        values: dict[str, object] = dict(
            evidence_id="e1",
            task_id="t1",
            run_id="run-1",
            session_id="s1",
            tool_name="submit_discussion_sheet",
            status="ok",
            wrote_paths=[rel],
            content_sha256=hashlib.sha256(b"docx").hexdigest(),
            verification=DiscussionVerification(
                "passed",
                tuple({"name": name, "status": "met"} for name in REQUIRED_CHECKS),
                page_count=1,
            ).as_metadata(),
        )
        values.update(overrides)
        return EvidenceRecord(**values)

    accepted = reviewer.evaluate(
        CompletionContract((criterion,)),
        [receipt()],
        run_id="run-1",
        session_id="s1",
        task_id="t1",
    )
    assert accepted.accepted

    changed = reviewer.evaluate(
        CompletionContract((criterion,)),
        [receipt(content_sha256="0" * 64)],
        run_id="run-1",
        session_id="s1",
        task_id="t1",
    )
    assert not changed.accepted

    other_run = reviewer.evaluate(
        CompletionContract((criterion,)),
        [receipt(run_id="run-2")],
        run_id="run-1",
        session_id="s1",
        task_id="t1",
    )
    assert not other_run.accepted

    other_verifier = reviewer.evaluate(
        CompletionContract((criterion,)),
        [receipt(verification={"verifier": "other", "checks": [{"name": "x", "status": "met"}]})],
        run_id="run-1",
        session_id="s1",
        task_id="t1",
    )
    assert not other_verifier.accepted

    mismatched_embedded_verifier = reviewer.evaluate(
        CompletionContract((criterion,)),
        [
            receipt(
                verification={
                    **receipt().verification,
                    "verifier": "other",
                }
            )
        ],
        run_id="run-1",
        session_id="s1",
        task_id="t1",
    )
    assert not mismatched_embedded_verifier.accepted

    failed_status = reviewer.evaluate(
        CompletionContract((criterion,)),
        [
            receipt(
                verification={
                    **receipt().verification,
                    "status": "failed",
                    "page_count": 2,
                }
            )
        ],
        run_id="run-1",
        session_id="s1",
        task_id="t1",
    )
    assert not failed_status.accepted

    from prismclaw.engine.execution.delivery import verifiers as verifier_registry

    with pytest.MonkeyPatch.context() as patch:
        name = criterion.verifier
        validator, _ = verifier_registry._VERIFIERS[name]
        patch.setitem(verifier_registry._VERIFIERS, name, (validator, lambda: False))
        no_renderer = reviewer.evaluate(
            CompletionContract((criterion,)),
            [receipt()],
            run_id="run-1",
            session_id="s1",
            task_id="t1",
        )
    assert not no_renderer.accepted


def test_failed_generation_preserves_foreign_file_in_own_job_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_compile(
        document: ExportDocument,
        theme: object,
    ) -> tuple[dict[str, Any], ...]:
        foreign = tmp_path / "sessions" / "s1" / "tool_results" / "job-cleanup" / "foreign.txt"
        foreign.write_text("keep", encoding="utf-8")
        raise RuntimeError("generation failed")

    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.compile_document",
        fail_compile,
    )

    with pytest.raises(RuntimeError, match="generation failed"):
        _generate_and_verify(
            payload=_payload(),
            workspace=tmp_path,
            session_root=tmp_path / "sessions" / "s1",
            job_id="job-cleanup",
        )

    job_dir = tmp_path / "sessions" / "s1" / "tool_results" / "job-cleanup"
    assert (job_dir / "foreign.txt").read_text(encoding="utf-8") == "keep"
    assert not (job_dir / "input.json").exists()


class _NoopCLI:
    def __init__(self, *args: object) -> None:
        pass

    def create(self) -> None:
        pass

    def close(self) -> None:
        pass

    def validate(self) -> None:
        pass


def test_existing_release_target_is_never_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    accepted = DiscussionVerification(
        "passed",
        tuple({"name": name, "status": "met"} for name in REQUIRED_CHECKS),
        page_count=1,
    )
    target = tmp_path / "sessions" / "s1" / "outbox" / "job-release" / FILENAME

    def verify(
        *,
        docx_path: Path,
        **kwargs: object,
    ) -> DiscussionVerification:
        docx_path.write_bytes(b"new complete document")
        target.write_bytes(b"old immutable release")
        return accepted

    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.compile_document",
        lambda *args: (),
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.OfficeCLI", _NoopCLI
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.run_batches",
        lambda *args: None,
    )
    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_discussion_sheet.verify_discussion_delivery",
        verify,
    )

    with pytest.raises(FileExistsError):
        _generate_and_verify(
            payload=_payload(),
            workspace=tmp_path,
            session_root=tmp_path / "sessions" / "s1",
            job_id="job-release",
        )

    assert target.read_bytes() == b"old immutable release"
