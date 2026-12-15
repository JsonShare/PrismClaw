"""submit_review_findings：唯一提交入口的端到端契约。"""

from __future__ import annotations

import asyncio
import io
import json
import os
import zipfile
from pathlib import Path

import pytest
from docx import Document

from prismclaw.engine.toolkit.file.workspace import hash_file_sha256
from prismclaw.engine.toolkit.office.submit_review_findings import (
    SubmitReviewFindingsTool,
)
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.infra.workspace_paths import ensure_session_layout
from prismclaw.schema.agent.data_types import AttachmentRef
from prismclaw.schema.agent.task_types import AttachmentManifestEntry, TaskSpec

TEXT = "Buyer shall pay within 30 days after invoice."


def _docx_bytes() -> bytes:
    doc = Document()
    doc.add_paragraph(TEXT)
    output = io.BytesIO()
    doc.save(output)
    return output.getvalue()


def _finding(**changes):
    value = {
        "id": "F1",
        "severity": "high",
        "clause": "1",
        "anchor": {"quote": TEXT},
        "issue": "付款期限过长",
        "basis": "合同约定",
        "action": "replace",
        "original_text": "30 days",
        "recommended_text": "14 days",
        "comment": "",
        "verified": True,
        "verification_note": "",
    }
    value.update(changes)
    return value


def _context(tmp_path: Path, *paths: str, missing_manifest: bool = False) -> ToolContext:
    context = ToolContext(workspace_id="w1", workspace_path=tmp_path, session_id="s1")
    if paths:
        context.attachment_refs = tuple(
            AttachmentRef(ref_id=f"att_{index}", path=path)
            for index, path in enumerate(paths, start=1)
        )
        context.task_spec = TaskSpec(
            task_id="t1",
            session_id="s1",
            goal="review",
            attachment_refs=[
                AttachmentManifestEntry.from_ref(
                    ref,
                    "0" * 64
                    if missing_manifest
                    else hash_file_sha256(tmp_path / ref.path),
                )
                for ref in context.attachment_refs
            ],
            designated_skills=[],
            delivery_contracts=["contract-review"],
        )
    return context


def _source_ref(context: ToolContext, name: str) -> str:
    return next(ref.ref_id for ref in context.attachment_refs if ref.name == name)


def _write_source(tmp_path: Path, name: str, data: bytes) -> Path:
    root = ensure_session_layout(tmp_path, "s1")
    path = root / "inbox" / name
    path.write_bytes(data)
    return root


def _result_text(result) -> str:
    return result.content[0].text


def _outbox_jobs(root: Path) -> list[Path]:
    return sorted(p for p in (root / "outbox").iterdir() if p.is_dir())


@pytest.mark.parametrize(
    ("reviewer", "expected_author"), [("测试", "测试"), ("  ", "PrismClaw")]
)
@pytest.mark.asyncio
async def test_submit_generates_deliverables(tmp_path, reviewer, expected_author):
    root = _write_source(tmp_path, "合同.docx", _docx_bytes())
    context = _context(tmp_path, "sessions/s1/inbox/合同.docx")
    result = await SubmitReviewFindingsTool().execute(
        {
            "_call_id": "c1",
            "source_ref": "att_1",
            "findings": [_finding()],
            "review": {"reviewer": reviewer},
        },
        context,
    )
    assert result.is_error is False
    text = _result_text(result)
    assert "F1" in text and "已落痕" in text and "outbox/" in text

    jobs = _outbox_jobs(root)
    assert len(jobs) == 1
    reviewed_docx = jobs[0] / "合同_审阅修订版.docx"
    assert reviewed_docx.is_file()
    assert (jobs[0] / "合同_审查意见书.md").is_file()
    with zipfile.ZipFile(reviewed_docx) as package:
        document_xml = package.read("word/document.xml")
    document_text = document_xml.decode("utf-8")
    assert f'w:author="{expected_author}"' in document_text
    assert 'w:author="PrismClaw 合同审查"' not in document_text

    audit_id = jobs[0].name
    job = root / "tool_results" / audit_id
    assert (job / "findings.json").is_file()
    report = json.loads((job / "apply_report.json").read_text(encoding="utf-8"))
    assert report["applied_inline"] == 1
    assert (
        report["total"] == report["applied_inline"] + report["applied_comment"] + report["skipped"]
    )

    from types import SimpleNamespace

    from prismclaw.engine.execution.control.evidence import record_tool_evidence
    from prismclaw.engine.execution.loop.runtime import _artifact_candidates

    evidence_files = result.runtime_control.evidence_files
    assert evidence_files
    assert all(path.startswith("sessions/s1/outbox/") for path in evidence_files)
    evidence = record_tool_evidence(
        task_id="t1",
        run_id="r1",
        session_id="s1",
        call=SimpleNamespace(name="submit_review_findings"),
        result=result,
        before={},
        after={},
        workspace_root=str(tmp_path),
        resolved_paths={},
    )
    assert set(evidence.wrote_paths) == set(evidence_files)
    get_candidates = _artifact_candidates(
        SimpleNamespace(
            request=SimpleNamespace(session_id="s1", confirmation_decision=None),
            tool_workspace_path=tmp_path,
            recovery=object(),
            initial_task_spec=SimpleNamespace(task_id="t1"),
            evidence_ledger=[evidence],
        )
    )
    candidates = get_candidates()
    assert str(jobs[0] / "合同_审查意见书.md") in candidates
    assert str(jobs[0] / "合同_审阅修订版.docx") in candidates


@pytest.mark.asyncio
async def test_submit_rejects_removed_source_selector_without_creating_job(tmp_path):
    _write_source(tmp_path, "合同.docx", _docx_bytes())
    result = await SubmitReviewFindingsTool().execute(
        {
            "_call_id": "c1",
            "source_name": "合同.docx",
            "source_ref": "att_1",
            "findings": [_finding()],
            "review": {},
        },
        _context(tmp_path, "sessions/s1/inbox/合同.docx"),
    )
    assert result.is_error is True
    assert "不支持的参数 source_name" in _result_text(result)
    assert not _outbox_jobs(ensure_session_layout(tmp_path, "s1"))


@pytest.mark.asyncio
async def test_submit_rejects_known_ref_whose_file_disappeared(tmp_path):
    root = ensure_session_layout(tmp_path, "s1")
    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_ref": "att_1", "findings": [_finding()], "review": {}},
        _context(
            tmp_path, "sessions/s1/inbox/不存在.docx", missing_manifest=True
        ),
    )
    assert result.is_error is True
    assert "原件不存在" in _result_text(result)
    assert not _outbox_jobs(root)


@pytest.mark.asyncio
async def test_submit_rejects_invalid_findings(tmp_path):
    _write_source(tmp_path, "合同.docx", _docx_bytes())
    invalid = _finding(recommended_text="")
    context = _context(tmp_path, "sessions/s1/inbox/合同.docx")
    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_ref": "att_1", "findings": [invalid], "review": {}},
        context,
    )
    assert result.is_error is True
    assert "recommended_text" in _result_text(result)
    root = ensure_session_layout(tmp_path, "s1")
    assert not _outbox_jobs(root)
    assert not list((root / "tool_results").iterdir())


@pytest.mark.asyncio
async def test_submit_accepts_minimal_delete_and_comment_findings(tmp_path):
    root = _write_source(tmp_path, "合同.docx", _docx_bytes())
    context = _context(tmp_path, "sessions/s1/inbox/合同.docx")
    findings = [
        {
            key: value
            for key, value in _finding(action="delete").items()
            if key not in {
                "original_text",
                "recommended_text",
                "comment",
                "verification_note",
            }
        },
        {
            **_finding(id="F2", action="comment", comment="建议明确付款节点"),
        },
    ]
    findings[1].pop("original_text")
    findings[1].pop("recommended_text")
    findings[1].pop("verification_note")

    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c-minimal", "source_ref": "att_1", "findings": findings, "review": {}},
        context,
    )

    assert result.is_error is False, _result_text(result)
    assert "F1" in _result_text(result) and "F2" in _result_text(result)
    job = _outbox_jobs(root)[0]
    archived = json.loads(
        (root / "tool_results" / job.name / "findings.json").read_text(encoding="utf-8")
    )
    by_id = {item["id"]: item for item in archived["findings"]}
    assert by_id["F1"]["original_text"] == TEXT
    assert by_id["F1"]["recommended_text"] == ""
    assert by_id["F2"]["original_text"] == ""
    assert by_id["F2"]["recommended_text"] == ""
    assert by_id["F2"]["verification_note"] == ""


@pytest.mark.asyncio
async def test_invalid_findings_compile_before_creating_job_dirs(tmp_path, caplog):
    caplog.set_level("INFO", logger="prismclaw.engine.toolkit.office.submit_review_findings")
    root = _write_source(tmp_path, "合同.docx", _docx_bytes())
    invalid = {
        key: value
        for key, value in _finding(
            action="replace",
            recommended_text="",
            issue="SECRET_ISSUE_MUST_NOT_BE_LOGGED",
        ).items()
        if key != "verification_note"
    }

    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c-invalid", "source_ref": "att_1", "findings": [invalid], "review": {}},
        _context(tmp_path, "sessions/s1/inbox/合同.docx"),
    )

    assert result.is_error is True
    text = _result_text(result)
    assert "改 `delete`" in text and "改 `comment`" in text
    assert result.metadata["error_code"] == "findings_validation_failed"
    assert result.metadata["issue_codes"] == {"required_nonempty": 1}
    assert "SECRET_ISSUE_MUST_NOT_BE_LOGGED" not in caplog.text
    assert "SECRET_ISSUE_MUST_NOT_BE_LOGGED" not in str(result.metadata)
    assert "action='replace'" not in caplog.text
    assert "replace" in caplog.text and "recommended_text" in caplog.text
    assert not _outbox_jobs(root)
    assert not list((root / "tool_results").iterdir())


@pytest.mark.asyncio
async def test_submit_accepts_findings_as_json_string_without_double_encoding(tmp_path):
    root = _write_source(tmp_path, "合同.docx", _docx_bytes())
    context = _context(tmp_path, "sessions/s1/inbox/合同.docx")

    result = await SubmitReviewFindingsTool().execute(
        {
            "_call_id": "c-json-string",
            "source_ref": "att_1",
            "findings": json.dumps([_finding()], ensure_ascii=False),
            "review": {},
        },
        context,
    )

    assert result.is_error is False, _result_text(result)
    jobs = _outbox_jobs(root)
    assert len(jobs) == 1
    archived = next((root / "tool_results" / jobs[0].name).glob("findings.json"))
    assert json.loads(archived.read_text(encoding="utf-8"))["findings"][0]["id"] == "F1"


@pytest.mark.asyncio
async def test_invalid_findings_string_reports_json_syntax_not_array_type(tmp_path):
    _write_source(tmp_path, "合同.docx", _docx_bytes())
    result = await SubmitReviewFindingsTool().execute(
        {
            "_call_id": "c-bad-json",
            "source_ref": "att_1",
            # 未转义的内层双引号，模拟截图中模型二次序列化失败的真实输入。
            "findings": '[{"action": "comment", "issue": "对"配合"职责存在交叉"}]',
            "review": {},
        },
        _context(tmp_path, "sessions/s1/inbox/合同.docx"),
    )

    text = _result_text(result)
    assert result.is_error is True
    assert "JSON 字符串" in text
    assert "不是合法 JSON" in text
    assert "行 1" in text and "列" in text
    assert "不要再次 json.dumps" in text


@pytest.mark.asyncio
async def test_comment_original_text_error_says_must_be_empty(tmp_path):
    _write_source(tmp_path, "合同.docx", _docx_bytes())
    invalid = _finding(
        action="comment",
        original_text=TEXT,
        recommended_text="",
        comment="建议明确付款节点",
    )
    result = await SubmitReviewFindingsTool().execute(
        {"source_ref": "att_1", "findings": [invalid], "review": {}},
        _context(tmp_path, "sessions/s1/inbox/合同.docx"),
    )

    text = _result_text(result)
    assert result.is_error is True
    assert "comment 动作的 original_text 必须留空" in text
    assert "不是 anchor.quote 的子串要求" in text


@pytest.mark.asyncio
async def test_submit_accepts_ref_in_inbox_refs(tmp_path):
    root = ensure_session_layout(tmp_path, "s1")
    refs_dir = root / "inbox" / ".refs"
    refs_dir.mkdir(parents=True)
    (refs_dir / "合同.docx").write_bytes(_docx_bytes())
    context = _context(tmp_path, "sessions/s1/inbox/.refs/合同.docx")

    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_ref": "att_1", "findings": [_finding()], "review": {}},
        context,
    )

    assert result.is_error is False, result.content[0].text
    jobs = _outbox_jobs(root)
    assert len(jobs) == 1
    # 归档 source.name 必须取实际选中文件，而不是模型额外提供的显示名。
    payload = json.loads(
        (root / "tool_results" / jobs[0].name / "findings.json").read_text(encoding="utf-8")
    )
    assert payload["source"]["name"] == "合同.docx"
    assert not Path(payload["source"]["path"]).is_absolute()


@pytest.mark.parametrize("path", ["/tmp/合同.docx", "../合同.docx", "inbox//合同.docx"])
def test_attachment_ref_requires_canonical_workspace_relative_path(path):
    with pytest.raises(ValueError, match="工作区相对"):
        AttachmentRef(ref_id="att_bad", path=path)


@pytest.mark.asyncio
async def test_submit_ref_always_selects_exact_path_even_same_basename(tmp_path):
    root = ensure_session_layout(tmp_path, "s1")
    first = root / "inbox" / "a"
    second = root / "inbox" / "b"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    (first / "合同.docx").write_bytes(_docx_bytes())
    (second / "合同.docx").write_bytes(_docx_bytes())
    context = _context(
        tmp_path,
        "sessions/s1/inbox/a/合同.docx",
        "sessions/s1/inbox/b/合同.docx",
    )
    result = await SubmitReviewFindingsTool().execute(
        {"source_ref": "att_2", "findings": [_finding()], "review": {}}, context
    )
    assert result.is_error is False, _result_text(result)
    job = root / "tool_results" / _outbox_jobs(root)[0].name
    payload = json.loads((job / "findings.json").read_text(encoding="utf-8"))
    assert payload["source"]["path"] == "sessions/s1/inbox/b/合同.docx"


@pytest.mark.asyncio
async def test_submit_unknown_ref_does_not_fall_back_to_guessing(tmp_path):
    _write_source(tmp_path, "合同.docx", _docx_bytes())
    result = await SubmitReviewFindingsTool().execute(
        {"source_ref": "att_missing", "findings": [_finding()], "review": {}},
        _context(tmp_path, "sessions/s1/inbox/合同.docx"),
    )
    assert result.is_error is True
    assert "不在本轮附件清单" in _result_text(result)


@pytest.mark.asyncio
async def test_submit_rejects_source_changed_after_task_manifest(tmp_path):
    root = _write_source(tmp_path, "合同.md", TEXT.encode())
    context = _context(tmp_path, "sessions/s1/inbox/合同.md")
    (root / "inbox" / "合同.md").write_text("任务恢复后被替换", encoding="utf-8")

    result = await SubmitReviewFindingsTool().execute(
        {"source_ref": "att_1", "findings": [_finding()], "review": {}},
        context,
    )

    assert result.is_error is True
    assert "attachment_changed" in _result_text(result)
    assert not _outbox_jobs(root)


@pytest.mark.asyncio
async def test_submit_ref_can_read_cross_session_file(tmp_path):
    root = ensure_session_layout(tmp_path, "s1")
    other = ensure_session_layout(tmp_path, "s2")
    (other / "inbox" / "源合同.docx").write_bytes(_docx_bytes())
    context = _context(tmp_path, "sessions/s2/inbox/源合同.docx")

    result = await SubmitReviewFindingsTool().execute(
        {"source_ref": "att_1", "findings": [_finding()], "review": {}},
        context,
    )

    assert result.is_error is False, result.content[0].text
    assert len(_outbox_jobs(root)) == 1


@pytest.mark.asyncio
async def test_submit_text_mode_only_opinion(tmp_path):
    root = _write_source(tmp_path, "粘贴合同.md", (TEXT + "\n其他条款").encode())
    context = _context(tmp_path, "sessions/s1/inbox/粘贴合同.md")
    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_ref": "att_1", "findings": [_finding()], "review": {}},
        context,
    )
    assert result.is_error is False
    job = _outbox_jobs(root)[0]
    assert (job / "粘贴合同_审查意见书.md").is_file()
    assert not list(job.glob("*_审阅修订版.docx"))
    assert not list(job.glob("*_审阅批注版.pdf"))


@pytest.mark.asyncio
async def test_submit_two_jobs_are_isolated(tmp_path):
    root = _write_source(tmp_path, "合同.md", TEXT.encode())
    tool = SubmitReviewFindingsTool()
    context = _context(tmp_path, "sessions/s1/inbox/合同.md")
    payload = {"_call_id": "c1", "source_ref": "att_1", "review": {}}
    first = await tool.execute({**payload, "findings": [_finding()]}, context)
    second = await tool.execute(
        {**payload, "findings": [_finding(id="F2", issue="第二次意见")]},
        context,
    )
    assert first.is_error is False and second.is_error is False
    jobs = _outbox_jobs(root)
    assert len(jobs) == 2
    opinions = [(job / "合同_审查意见书.md").read_text(encoding="utf-8") for job in jobs]
    assert any("F1" in text and "F2" not in text for text in opinions)
    assert any("F2" in text and "F1" not in text for text in opinions)


@pytest.mark.asyncio
async def test_concurrent_distinct_calls_have_isolated_jobs(tmp_path, monkeypatch):
    root = _write_source(tmp_path, "合同.md", (TEXT + "\n其他条款").encode())
    context = _context(tmp_path, "sessions/s1/inbox/合同.md")
    tool = SubmitReviewFindingsTool()
    real_datetime = __import__(
        "prismclaw.engine.toolkit.office.submit_review_findings",
        fromlist=["datetime"],
    ).datetime
    sequences = iter(range(2))

    class DistinctDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 15, 12, 0, next(sequences), tzinfo=tz)

    monkeypatch.setattr(
        "prismclaw.engine.toolkit.office.submit_review_findings.datetime",
        DistinctDateTime,
    )

    async def submit(call_id: str, issue: str):
        return await tool.execute(
            {
                "_call_id": call_id,
                "source_ref": "att_1",
                "review": {},
                "findings": [_finding(id=call_id, issue=issue)],
            },
            context,
        )

    first, second = await asyncio.gather(
        submit("c-a", "合成意见 A"),
        submit("c-b", "合成意见 B"),
    )
    assert first.is_error is False, _result_text(first)
    assert second.is_error is False, _result_text(second)
    jobs = _outbox_jobs(root)
    assert len(jobs) == 2
    for job in jobs:
        archived = json.loads(
            (root / "tool_results" / job.name / "findings.json").read_text("utf-8")
        )
        assert len(archived["findings"]) == 1
        assert archived["findings"][0]["id"] in {"c-a", "c-b"}


@pytest.mark.asyncio
async def test_submit_requires_session_context(tmp_path):
    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_ref": "att_1", "findings": [_finding()], "review": {}},
        ToolContext(workspace_id="w1", workspace_path=tmp_path, session_id=""),
    )
    assert result.is_error is True
    assert "缺少会话上下文" in _result_text(result)


@pytest.mark.parametrize("target", ["internal", "external"])
@pytest.mark.asyncio
async def test_attachment_route_preserves_symlink_for_submit_rejection(tmp_path, target):
    from prismclaw.engine.execution.request.attachments import route_attachments_for_turn

    root = _write_source(tmp_path, "合同.docx", _docx_bytes())
    outside = tmp_path / "outside.docx"
    outside.write_bytes(_docx_bytes())
    link_target = root / "inbox" / "合同.docx" if target == "internal" else outside
    os.symlink(link_target, root / "inbox" / "链接.docx")

    decision = route_attachments_for_turn(
        user_message="审查",
        raw_attachments=[{
            "type": "file",
            "path": "sessions/s1/inbox/链接.docx",
            "name": "链接.docx",
        }],
        workspace_path=tmp_path,
        session_id="s1",
    )
    assert len(decision.references) == 1
    context = _context(tmp_path, decision.references[0].path)
    result = await SubmitReviewFindingsTool().execute(
        {
            "source_ref": "att_1",
            "findings": [_finding()],
            "review": {},
        },
        context,
    )
    assert result.is_error is True
    assert "符号链接" in _result_text(result)
    assert not _outbox_jobs(root)


@pytest.mark.parametrize("linked_dir", ["outbox", "tool_results"])
@pytest.mark.asyncio
async def test_submit_rejects_linked_delivery_dir_without_writing_other_session(
    tmp_path, linked_dir
):
    s1 = ensure_session_layout(tmp_path, "s1")
    s2 = ensure_session_layout(tmp_path, "s2")
    source = s1 / "inbox" / "合同.docx"
    source.write_bytes(_docx_bytes())
    os.rename(s1 / linked_dir, s1 / f"{linked_dir}_real")
    os.symlink(s2 / linked_dir, s1 / linked_dir)

    result = await SubmitReviewFindingsTool().execute(
        {"source_ref": "att_1", "findings": [_finding()], "review": {}},
        _context(tmp_path, "sessions/s1/inbox/合同.docx"),
    )

    assert result.is_error is True
    assert "交付目录不安全" in _result_text(result)
    assert not list((s2 / linked_dir).iterdir())
    assert not list((s1 / f"{linked_dir}_real").glob("audit_*"))


@pytest.mark.parametrize("linked_dir", ["outbox", "tool_results"])
@pytest.mark.asyncio
async def test_submit_rejects_existing_audit_directory_link(
    tmp_path, linked_dir, monkeypatch
):
    s1 = ensure_session_layout(tmp_path, "s1")
    s2 = ensure_session_layout(tmp_path, "s2")
    source = s1 / "inbox" / "合同.docx"
    source.write_bytes(_docx_bytes())
    audit_id = "audit_20261208T120000000000_1"

    import prismclaw.engine.toolkit.office.submit_review_findings as submit_mod

    class FixedDateTime(submit_mod.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 8, 12, 0, 0, 0, tzinfo=tz)

    monkeypatch.setattr(submit_mod, "datetime", FixedDateTime)
    monkeypatch.setattr(submit_mod.os, "getpid", lambda: 1)
    job_link = s1 / linked_dir / audit_id
    os.symlink(s2 / linked_dir, job_link)

    result = await SubmitReviewFindingsTool().execute(
        {"source_ref": "att_1", "findings": [_finding()], "review": {}},
        _context(tmp_path, "sessions/s1/inbox/合同.docx"),
    )

    assert result.is_error is True
    assert "job 目录已存在" in _result_text(result)
    assert not list((s2 / linked_dir).glob(f"{audit_id}*"))


@pytest.mark.parametrize("target", ["internal", "external"])
@pytest.mark.asyncio
async def test_submit_rejects_symlink_source(tmp_path, target):
    """source_ref 指向的路径任一级是符号链接都必须拒绝，不得跟随读取。"""
    root = _write_source(tmp_path, "合同.docx", _docx_bytes())
    outside = tmp_path / "outside.docx"
    outside.write_bytes(_docx_bytes())
    link_target = root / "inbox" / "合同.docx" if target == "internal" else outside
    os.symlink(link_target, root / "inbox" / "链接.docx")
    context = _context(tmp_path, "sessions/s1/inbox/链接.docx")
    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_ref": "att_1", "findings": [_finding()], "review": {}},
        context,
    )
    assert result.is_error is True
    assert "符号链接" in _result_text(result)
    assert not _outbox_jobs(root)
