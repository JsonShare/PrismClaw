"""submit_review_findings：唯一提交入口的端到端契约。"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest
from docx import Document

from prismclaw.engine.toolkit.office.submit_review_findings import (
    SubmitReviewFindingsTool,
)
from prismclaw.engine.execution.request.attachments import AttachmentRef
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.infra.workspace_paths import ensure_session_layout

TEXT = "Buyer shall pay within 30 days after invoice."


def _docx_bytes() -> bytes:
    doc = Document()
    doc.add_paragraph(TEXT)
    output = io.BytesIO()
    doc.save(output)
    return output.getvalue()


def _finding(**changes):
    value = {
        "id": "F1", "severity": "high", "clause": "1",
        "anchor": {"quote": TEXT}, "issue": "付款期限过长", "basis": "合同约定",
        "action": "replace", "original_text": "30 days", "recommended_text": "14 days",
        "comment": "", "verified": True, "verification_note": "",
    }
    value.update(changes)
    return value


def _context(tmp_path: Path) -> ToolContext:
    return ToolContext(workspace_id="w1", workspace_path=tmp_path, session_id="s1")


def _write_source(tmp_path: Path, name: str, data: bytes) -> Path:
    root = ensure_session_layout(tmp_path, "s1")
    path = root / "inbox" / name
    path.write_bytes(data)
    return root


def _result_text(result) -> str:
    return result.content[0].text


def _outbox_jobs(root: Path) -> list[Path]:
    return sorted(p for p in (root / "outbox").iterdir() if p.is_dir())


@pytest.mark.asyncio
async def test_submit_generates_deliverables(tmp_path):
    root = _write_source(tmp_path, "合同.docx", _docx_bytes())
    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_name": "合同.docx",
         "findings": [_finding()], "review": {"reviewer": "测试"}},
        _context(tmp_path),
    )
    assert result.is_error is False
    text = _result_text(result)
    assert "F1" in text and "已落痕" in text and "outbox/" in text

    jobs = _outbox_jobs(root)
    assert len(jobs) == 1
    assert (jobs[0] / "合同_审阅修订版.docx").is_file()
    assert (jobs[0] / "合同_审查意见书.md").is_file()

    audit_id = jobs[0].name
    job = root / "tool_results" / audit_id
    assert (job / "findings.json").is_file()
    report = json.loads((job / "apply_report.json").read_text(encoding="utf-8"))
    assert report["applied_inline"] == 1
    assert report["total"] == report["applied_inline"] + report["applied_comment"] + report["skipped"]


@pytest.mark.parametrize("source_name", ["../outside.docx", "sub/inner.docx", ".", "..", "a\\b.docx"])
@pytest.mark.asyncio
async def test_submit_rejects_path_traversal(tmp_path, source_name):
    _write_source(tmp_path, "合同.docx", _docx_bytes())
    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_name": source_name,
         "findings": [_finding()], "review": {}},
        _context(tmp_path),
    )
    assert result.is_error is True
    assert "纯文件名" in _result_text(result)
    assert not _outbox_jobs(ensure_session_layout(tmp_path, "s1"))


@pytest.mark.asyncio
async def test_submit_rejects_missing_source(tmp_path):
    root = ensure_session_layout(tmp_path, "s1")
    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_name": "不存在.docx",
         "findings": [_finding()], "review": {}},
        _context(tmp_path),
    )
    assert result.is_error is True
    assert "原件不存在" in _result_text(result)
    assert not _outbox_jobs(root)


@pytest.mark.asyncio
async def test_submit_rejects_invalid_findings(tmp_path):
    _write_source(tmp_path, "合同.docx", _docx_bytes())
    invalid = _finding(recommended_text="")
    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_name": "合同.docx",
         "findings": [invalid], "review": {}},
        _context(tmp_path),
    )
    assert result.is_error is True
    assert "recommended_text" in _result_text(result)
    root = ensure_session_layout(tmp_path, "s1")
    assert not _outbox_jobs(root)
    assert not list((root / "tool_results").iterdir())


@pytest.mark.asyncio
async def test_submit_accepts_ref_in_inbox_refs(tmp_path):
    root = ensure_session_layout(tmp_path, "s1")
    refs_dir = root / "inbox" / ".refs"
    refs_dir.mkdir(parents=True)
    (refs_dir / "合同.docx").write_bytes(_docx_bytes())
    context = _context(tmp_path)
    context.attachment_refs = (
        AttachmentRef(
            ref_id="att_1",
            path="sessions/s1/inbox/.refs/合同.docx",
            model_path="inbox/.refs/合同.docx",
            name="合同.docx",
            kind="reference",
        ),
    )

    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_ref": "att_1", "findings": [_finding()], "review": {}},
        context,
    )

    assert result.is_error is False, result.content[0].text
    jobs = _outbox_jobs(root)
    assert len(jobs) == 1
    # 只传 source_ref 时 source_name 是空串：留档必须落实际读到的文件名，
    # 否则 findings.json 的来源名为空，事后无从确认审的是哪一份。
    payload = json.loads(
        (root / "tool_results" / jobs[0].name / "findings.json").read_text(encoding="utf-8")
    )
    assert payload["source"]["name"] == "合同.docx"


@pytest.mark.asyncio
async def test_submit_ambiguous_source_name_requires_ref(tmp_path):
    root = ensure_session_layout(tmp_path, "s1")
    refs_dir = root / "inbox" / ".refs"
    refs_dir.mkdir(parents=True)
    for sub in (refs_dir / "a", refs_dir / "b"):
        sub.mkdir()
        (sub / "合同.docx").write_bytes(_docx_bytes())
    context = _context(tmp_path)
    context.attachment_refs = tuple(
        AttachmentRef(
            ref_id=f"att_{index}",
            path=f"sessions/s1/inbox/.refs/{sub}/合同.docx",
            model_path=f"inbox/.refs/{sub}/合同.docx",
            name="合同.docx",
            kind="reference",
        )
        for index, sub in enumerate(("a", "b"), start=1)
    )

    result = await SubmitReviewFindingsTool().execute(
        {"source_name": "合同.docx", "findings": [_finding()], "review": {}},
        context,
    )

    assert result.is_error is True
    assert "对应多个本轮附件" in _result_text(result)
    assert "att_1" in _result_text(result) and "att_2" in _result_text(result)
    assert not (root / "outbox").exists() or not list((root / "outbox").iterdir())


@pytest.mark.asyncio
async def test_submit_unknown_ref_does_not_fall_back_to_guessing(tmp_path):
    _write_source(tmp_path, "合同.docx", _docx_bytes())
    result = await SubmitReviewFindingsTool().execute(
        {"source_ref": "att_missing", "findings": [_finding()], "review": {}},
        _context(tmp_path),
    )
    assert result.is_error is True
    assert "不在本轮附件清单" in _result_text(result)


@pytest.mark.asyncio
async def test_submit_ref_can_read_cross_session_file(tmp_path):
    root = ensure_session_layout(tmp_path, "s1")
    other = ensure_session_layout(tmp_path, "s2")
    (other / "inbox" / "源合同.docx").write_bytes(_docx_bytes())
    context = _context(tmp_path)
    context.attachment_refs = (
        AttachmentRef(
            ref_id="att_cross",
            path="sessions/s2/inbox/源合同.docx",
            model_path="sessions/s2/inbox/源合同.docx",
            name="源合同.docx",
        ),
    )

    result = await SubmitReviewFindingsTool().execute(
        {"source_ref": "att_cross", "findings": [_finding()], "review": {}},
        context,
    )

    assert result.is_error is False, result.content[0].text
    assert len(_outbox_jobs(root)) == 1


@pytest.mark.asyncio
async def test_submit_text_mode_only_opinion(tmp_path):
    root = _write_source(tmp_path, "粘贴合同.md", (TEXT + "\n其他条款").encode())
    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_name": "粘贴合同.md",
         "findings": [_finding()], "review": {}},
        _context(tmp_path),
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
    payload = {"_call_id": "c1", "source_name": "合同.md", "review": {}}
    first = await tool.execute({**payload, "findings": [_finding()]}, _context(tmp_path))
    second = await tool.execute(
        {**payload, "findings": [_finding(id="F2", issue="第二次意见")]},
        _context(tmp_path),
    )
    assert first.is_error is False and second.is_error is False
    jobs = _outbox_jobs(root)
    assert len(jobs) == 2
    opinions = [(job / "合同_审查意见书.md").read_text(encoding="utf-8") for job in jobs]
    assert any("F1" in text and "F2" not in text for text in opinions)
    assert any("F2" in text and "F1" not in text for text in opinions)


@pytest.mark.asyncio
async def test_submit_requires_session_context(tmp_path):
    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_name": "合同.docx",
         "findings": [_finding()], "review": {}},
        ToolContext(workspace_id="w1", workspace_path=tmp_path, session_id=""),
    )
    assert result.is_error is True
    assert "缺少会话上下文" in _result_text(result)


@pytest.mark.parametrize("target,expected", [
    ("internal", "符号链接"),
    ("external", "越出 inbox"),
])
@pytest.mark.asyncio
async def test_submit_rejects_symlink_source(tmp_path, target, expected):
    """inbox 内符号链接与指向 inbox 外的链接都必须拒绝，原件不得被跟随读取。"""
    root = _write_source(tmp_path, "合同.docx", _docx_bytes())
    outside = tmp_path / "outside.docx"
    outside.write_bytes(_docx_bytes())
    link_target = root / "inbox" / "合同.docx" if target == "internal" else outside
    os.symlink(link_target, root / "inbox" / "链接.docx")
    result = await SubmitReviewFindingsTool().execute(
        {"_call_id": "c1", "source_name": "链接.docx",
         "findings": [_finding()], "review": {}},
        _context(tmp_path),
    )
    assert result.is_error is True
    assert expected in _result_text(result)
    assert not _outbox_jobs(root)
