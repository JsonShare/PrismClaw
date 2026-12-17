"""submit_document_review 的真实 TXT 发布、回执与权限测试。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from prismclaw.engine.execution.control.artifacts import ArtifactScanner
from prismclaw.engine.execution.control.completion import (
    CompletionContract,
    CompletionReviewer,
    Criterion,
)
from prismclaw.engine.execution.control.kernel import CompletionState
from prismclaw.engine.execution.delivery.verifiers import ReceiptContext, receipt_valid
from prismclaw.engine.toolkit.document_review.profile import contract_for_skill
from prismclaw.engine.toolkit.document_review.submit_tool import SubmitDocumentReviewTool
from prismclaw.engine.toolkit.office.review_delivery import DeliveryRequest
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.infra.workspace_paths import ensure_session_layout
from prismclaw.runtime.skills.parser import parse_skill_file
from prismclaw.schema.agent.data_types import AttachmentRef
from prismclaw.schema.agent.task_runtime import EvidenceRecord
from prismclaw.schema.agent.task_types import AttachmentManifestEntry, DeliveryContract, TaskSpec
from prismclaw.schema.content.content_types import ToolResult
from prismclaw.schema.services.skills import SkillManifest

SESSION = "session-1"
TASK = "task-1"
RUN = "run-1"


def _real_contract(expert: str = "contract-review") -> DeliveryContract:
    root = Path(__file__).resolve().parents[3] / ".prismclaw/experts"
    path = root / expert / "skills/commercial-review-workflow/SKILL.md"
    return contract_for_skill(
        parse_skill_file(path),
        skill_ref=f"{expert}:commercial-review-workflow",
    )


def _context(
    tmp_path: Path,
    *,
    contract: DeliveryContract,
    active: bool = True,
    depth: int = 0,
    expert: str = "contract-review",
) -> tuple[ToolContext, Path, str]:
    layout = ensure_session_layout(tmp_path, SESSION)
    source = layout / "inbox" / "contract.txt"
    source.write_text("甲方应在三日内付款。\n", encoding="utf-8")
    sha = hashlib.sha256(source.read_bytes()).hexdigest()
    rel = f"sessions/{SESSION}/inbox/contract.txt"
    spec = TaskSpec(
        task_id=TASK,
        session_id=SESSION,
        goal="审查",
        attachment_refs=[AttachmentManifestEntry(path=rel, sha256=sha)],
        designated_skills=[],
        review_contract=contract,
    )
    invocation = (
        {
            "is_active": True,
            "identities": [{"name": "commercial-review-workflow", "expert_name": expert}],
        }
        if active
        else None
    )
    state = CompletionState(task_id=TASK, review_contract=contract)
    context = ToolContext(
        workspace_id="w",
        workspace_path=tmp_path,
        session_id=SESSION,
        task_id=TASK,
        task_spec=spec,
        completion_state=state,
        subagent_depth=depth,
        attachment_refs=(AttachmentRef(ref_id="att-1", path=rel),),
        invoked_skill_state={"active_invocation": invocation},
        callable_tools=frozenset({"submit_document_review"}),
    )
    return context, source, sha


async def _submit(tmp_path: Path) -> tuple[ToolContext, ToolResult, dict]:
    contract = _real_contract()
    context, _, _ = _context(tmp_path, contract=contract)
    result = await SubmitDocumentReviewTool().execute(
        {
            "_call_id": "call-1",
            "source_ref": "att-1",
            "findings": [_finding()],
            "review": {"reviewer": "测试审阅人", "stance": "甲方"},
        },
        context,
    )
    assert not result.is_error, result.content[0].text
    return context, result, result.metadata["delivery_verification"]


def _finding() -> dict:
    return {
        "id": "F001",
        "severity": "high",
        "clause": "第一条",
        "basis": "仅依据合同原文，未做外部法条核验",
        "anchor": {"quote": "甲方应在三日内付款。"},
        "issue": "付款期限起算点不明确。",
        "comment": "建议明确付款期限自验收合格之日起算。",
        "action": "comment",
        "verified": False,
        "verification_note": "需结合完整合同确认起算点。",
    }


@pytest.mark.asyncio
async def test_txt_submission_publishes_report_and_valid_receipt(tmp_path: Path) -> None:
    contract = _real_contract()
    context, _, sha = _context(tmp_path, contract=contract)

    result = await SubmitDocumentReviewTool().execute(
        {
            "_call_id": "call-1",
            "source_ref": "att-1",
            "findings": [_finding()],
            "review": {"reviewer": "测试审阅人", "stance": "甲方"},
        },
        context,
    )

    assert not result.is_error, result.content[0].text
    verification = result.metadata["delivery_verification"]
    report_rel = verification["report_path"]
    report = tmp_path / report_rel
    context_data = ReceiptContext(report_path=report, task_spec=context.task_spec)
    assert receipt_valid(verification["verifier"], verification, context_data)
    assert verification["source"]["sha256"] == sha
    assert verification["profile_fingerprint"] == contract.profile_fingerprint
    assert report.is_file() and report.stat().st_size > 0
    text = report.read_text(encoding="utf-8")
    assert "# 合同审查意见书" in text
    assert "付款期限起算点不明确" in text
    assert "不构成法律意见" in text
    assert result.metadata["content_sha256"] == hashlib.sha256(report.read_bytes()).hexdigest()

    record = EvidenceRecord(
        evidence_id="ev-1",
        task_id=TASK,
        run_id=RUN,
        session_id=SESSION,
        tool_name="submit_document_review",
        status="ok",
        wrote_paths=list(result.runtime_control.evidence_files),
        content_sha256=result.metadata["content_sha256"],
        verification=verification,
    )
    reviewer = CompletionReviewer(
        ArtifactScanner(tmp_path),
        session_root=tmp_path / "sessions" / SESSION,
        allow_prior_task_writes=True,
    )
    criteria = (
        Criterion(
            "template_verified",
            report_rel,
            verifier=verification["verifier"],
        ),
    )
    review = reviewer.evaluate(
        CompletionContract(criteria),
        [record],
        run_id="other-run",
        session_id=SESSION,
        task_id=TASK,
        task_spec=context.task_spec,
    )
    assert review.accepted, review.describe()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expert", "title"),
    [
        ("contract-review", "合同审查意见书"),
        ("equity-dispute", "公司治理文件审查意见书"),
        ("ipo-legal", "并购交易文件审查意见书"),
    ],
)
async def test_each_expert_profile_drives_real_txt_delivery(
    tmp_path: Path, expert: str, title: str
) -> None:
    contract = _real_contract(expert)
    context, _, _ = _context(tmp_path, contract=contract, expert=expert)

    result = await SubmitDocumentReviewTool().execute(
        {
            "source_ref": "att-1",
            "findings": [_finding()],
            "review": {"reviewer": "测试审阅人"},
        },
        context,
    )

    assert not result.is_error, result.content[0].text
    verification = result.metadata["delivery_verification"]
    report = tmp_path / verification["report_path"]
    text = report.read_text(encoding="utf-8")
    profile = contract.profile
    assert f"# {title}" in text
    assert profile["report"]["disclaimer"] in text
    assert profile["report"]["source_note"] in text
    assert verification["profile_fingerprint"] == contract.profile_fingerprint
    assert verification["source"]["sha256"]


@pytest.mark.asyncio
@pytest.mark.parametrize("expert", ["contract-review", "equity-dispute", "ipo-legal"])
@pytest.mark.parametrize("fmt", ["docx", "pdf"])
async def test_office_submission_binds_real_artifact_and_apply_report(
    tmp_path: Path, expert: str, fmt: str
) -> None:
    from tests.engine.toolkit.test_review_delivery import TEXT, docx_bytes, pdf_bytes

    contract = _real_contract(expert)
    context, source, _ = _context(tmp_path, contract=contract, expert=expert)
    office_source = source.with_suffix(f".{fmt}")
    raw = docx_bytes([TEXT]) if fmt == "docx" else pdf_bytes(TEXT)
    office_source.write_bytes(raw)
    source.unlink()
    rel = f"sessions/{SESSION}/inbox/{office_source.name}"
    sha = hashlib.sha256(raw).hexdigest()
    context.task_spec = context.task_spec.model_copy(
        update={
            "attachment_refs": [
                AttachmentManifestEntry(path=rel, sha256=sha),
            ]
        }
    )
    context.attachment_refs = (AttachmentRef(ref_id="att-1", path=rel),)
    finding = _finding()
    finding["anchor"] = {"quote": TEXT}
    finding.update(
        {
            "action": "replace",
            "original_text": "30 days",
            "recommended_text": "14 days",
            "comment": "建议缩短付款期限",
            "verified": True,
            "verification_note": "",
        }
    )

    result = await SubmitDocumentReviewTool().execute(
        {"source_ref": "att-1", "findings": [finding], "review": {}},
        context,
    )

    assert not result.is_error, result.content[0].text
    verification = result.metadata["delivery_verification"]
    report = tmp_path / verification["report_path"]
    assert receipt_valid(
        verification["verifier"],
        verification,
        ReceiptContext(report_path=report, task_spec=context.task_spec),
    )
    artifacts = [
        path
        for path in report.parent.iterdir()
        if path.suffix.lower() in {".docx", ".pdf"}
    ]
    assert len(artifacts) == 1

    job_id = verification["job_id"]
    apply_path = (
        tmp_path / "sessions" / SESSION / "tool_results" / job_id / "apply_report.json"
    )
    injected = report.parent / "injected.docx"
    injected.write_bytes(b"replacement artifact")
    forged_report = json.loads(apply_path.read_text(encoding="utf-8"))
    forged_report["artifact_sha256"] = hashlib.sha256(injected.read_bytes()).hexdigest()
    apply_path.write_text(json.dumps(forged_report), encoding="utf-8")
    artifacts[0].unlink()
    forged_verification = {
        **verification,
        "apply_report_sha256": hashlib.sha256(apply_path.read_bytes()).hexdigest(),
    }
    assert not receipt_valid(
        verification["verifier"],
        forged_verification,
        ReceiptContext(report_path=report, task_spec=context.task_spec),
    )


@pytest.mark.asyncio
async def test_receipt_rejects_wrong_contract_source_and_apply_report(
    tmp_path: Path,
) -> None:
    context, _, verification = await _submit(tmp_path)
    report = tmp_path / verification["report_path"]
    original_report_bytes = report.read_bytes()

    def valid(spec: TaskSpec | None = context.task_spec, data: dict | None = None) -> bool:
        return receipt_valid(
            verification["verifier"],
            data or verification,
            ReceiptContext(report_path=report, task_spec=spec),
        )

    assert valid()
    other_contract = _real_contract("equity-dispute")
    changed_spec = context.task_spec.model_copy(
        update={"review_contract": other_contract}
    )
    assert not valid(changed_spec)
    wrong_source = {
        **verification,
        "source": {"path": verification["source"]["path"], "sha256": "0" * 64},
    }
    assert not valid(data=wrong_source)

    job_id = verification["job_id"]
    apply_path = tmp_path / "sessions" / SESSION / "tool_results" / job_id / "apply_report.json"
    original = apply_path.read_text(encoding="utf-8")
    apply_path.write_text("{}", encoding="utf-8")
    assert not valid()
    apply_path.write_text(original, encoding="utf-8")
    assert valid()
    apply_report = json.loads(original)
    apply_report["total"] += 1
    apply_path.write_text(json.dumps(apply_report), encoding="utf-8")
    assert not valid()

    apply_path.write_text(original, encoding="utf-8")
    assert valid()
    wrong_engine = json.loads(original)
    wrong_engine["engine"]["name"] = "other:review"
    apply_path.write_text(json.dumps(wrong_engine), encoding="utf-8")
    assert not valid()

    apply_path.write_text(original, encoding="utf-8")
    assert valid()
    tampered = json.loads(original)
    tampered["applied_comment"] = tampered["total"]
    tampered["skipped"] = 0
    for item in tampered["items"]:
        item["delivery_status"] = "applied"
    apply_path.write_text(json.dumps(tampered), encoding="utf-8")
    assert not valid()

    apply_path.write_text(original, encoding="utf-8")
    assert valid()
    report.write_bytes(b"")
    empty_report = {
        **verification,
        "report_sha256": hashlib.sha256(b"").hexdigest(),
    }
    assert not valid(data=empty_report)
    report.write_bytes(original_report_bytes)
    assert valid()

    artifact = report.parent / "injected.docx"
    artifact.write_bytes(b"not a real docx")
    forged = json.loads(original)
    forged["artifact_sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
    apply_path.write_text(json.dumps(forged), encoding="utf-8")
    assert not valid()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("review", "message"),
    [
        ({"unknown": "value"}, "不支持的参数"),
        ({"reviewer": 3}, "必须是长度不超过 30 的字符串"),
        ({"stance": None}, "必须是长度不超过 40 的字符串"),
        ({"document_type": "x" * 81}, "长度不超过 80"),
    ],
)
async def test_review_context_rejects_unknown_or_invalid_values(
    tmp_path: Path, review: dict, message: str
) -> None:
    contract = _real_contract()
    context, _, _ = _context(tmp_path, contract=contract)

    result = await SubmitDocumentReviewTool().execute(
        {"source_ref": "att-1", "findings": [_finding()], "review": review},
        context,
    )

    assert result.is_error
    assert message in result.content[0].text
    assert not list((tmp_path / "sessions" / SESSION / "outbox").glob("review_*"))


@pytest.mark.asyncio
async def test_partial_publish_is_reported_as_published_without_receipt(
    tmp_path: Path,
) -> None:
    context, _, _ = await _submit(tmp_path)

    def fake_deliver(request: DeliveryRequest) -> dict:
        request.outbox.mkdir(parents=True, exist_ok=True)
        artifact = request.outbox / "contract.docx"
        artifact.write_bytes(b"docx")
        report = request.outbox / "contract_审查意见书.md"
        report.write_text("report", encoding="utf-8")
        return {
            "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest(),
            "artifact_name": artifact.name,
            "artifact_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
            "total": 1,
            "applied_inline": 1,
            "applied_comment": 0,
            "skipped": 0,
            "delivery_notice": "",
        }

    real_link = os.link
    calls = 0

    def fail_second_link(src: str | Path, dst: str | Path) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("report target unavailable")
        real_link(src, dst)

    module = "prismclaw.engine.toolkit.document_review.submit_tool"
    with (
        patch(f"{module}.deliver", side_effect=fake_deliver),
        patch(f"{module}.os.link", side_effect=fail_second_link),
    ):
        result = await SubmitDocumentReviewTool().execute(
            {"source_ref": "att-1", "findings": [_finding()], "review": {}},
            context,
        )

    assert result.is_error
    assert result.metadata["error_code"] == "published_without_receipt"
    published = result.runtime_control.evidence_files
    assert len(published) == 1 and published[0].endswith("contract.docx")
    published_path = tmp_path / published[0]
    assert published_path.is_file()
    assert not (published_path.parent / "contract_审查意见书.md").exists()
    assert "不要重复提交" in result.content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("active", "depth", "expected"),
    [
        (False, 0, "canonical"),
        (True, 1, "子代理"),
    ],
)
async def test_submit_rejects_missing_identity_and_subagent(
    tmp_path: Path, active: bool, depth: int, expected: str
) -> None:
    contract = _real_contract()
    context, _, _ = _context(tmp_path, contract=contract, active=active, depth=depth)
    result = await SubmitDocumentReviewTool().execute(
        {"source_ref": "att-1", "findings": [_finding()], "review": {}},
        context,
    )
    assert result.is_error
    assert expected in result.content[0].text


@pytest.mark.asyncio
async def test_merged_tool_union_cannot_borrow_another_skill_identity(
    tmp_path: Path,
) -> None:
    contract = _real_contract()
    context, _, _ = _context(tmp_path, contract=contract)
    context.invoked_skill_state["active_invocation"]["identities"] = [
        {"name": "commercial-review-workflow", "expert_name": "equity-dispute"},
        {"name": "other-skill", "expert_name": "contract-review"},
    ]

    result = await SubmitDocumentReviewTool().execute(
        {"source_ref": "att-1", "findings": [_finding()], "review": {}},
        context,
    )

    assert result.is_error
    assert "禁止借用其他技能的合并授权" in result.content[0].text
    outbox = tmp_path / "sessions" / SESSION / "outbox"
    assert not list(outbox.glob("review_*"))


def test_source_ref_cannot_contain_parent_traversal() -> None:
    with pytest.raises(ValueError, match="规范的工作区相对 POSIX 路径"):
        AttachmentRef(ref_id="att-1", path="../outside.txt")


@pytest.mark.asyncio
async def test_symlink_attachment_is_rejected_before_job_creation(tmp_path: Path) -> None:
    contract = _real_contract()
    context, source, _ = _context(tmp_path, contract=contract)
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    source.unlink()
    source.symlink_to(outside)

    result = await SubmitDocumentReviewTool().execute(
        {"source_ref": "att-1", "findings": [_finding()], "review": {}},
        context,
    )

    assert result.is_error
    assert "submit_document_review" in result.content[0].text
    assert not list((tmp_path / "sessions" / SESSION / "outbox").glob("review_*"))


@pytest.mark.asyncio
async def test_changed_attachment_is_rejected_before_job_creation(tmp_path: Path) -> None:
    contract = _real_contract()
    context, source, _ = _context(tmp_path, contract=contract)
    source.write_text("原件已变化", encoding="utf-8")
    result = await SubmitDocumentReviewTool().execute(
        {"source_ref": "att-1", "findings": [_finding()], "review": {}},
        context,
    )
    assert result.is_error
    assert "attachment_changed" in result.content[0].text
    assert not list((tmp_path / "sessions" / SESSION / "outbox").glob("review_*"))


@pytest.mark.asyncio
async def test_business_schema_uses_persisted_profile_not_latest_file(tmp_path: Path) -> None:
    contract = _real_contract()
    context, _, _ = _context(tmp_path, contract=contract)
    schema = SubmitDocumentReviewTool().schema_for(contract)
    assert set(schema["properties"]["findings"]["items"]["required"]) >= {
        "severity",
        "clause",
        "basis",
    }
    assert "high" in schema["properties"]["findings"]["items"]["properties"]["severity"]["enum"]


@pytest.mark.asyncio
async def test_generation_failure_cleans_only_known_job_files(tmp_path: Path) -> None:
    contract = _real_contract()
    context, _, _ = _context(tmp_path, contract=contract)

    def fail_after_writing(request: DeliveryRequest) -> None:
        request.report.parent.mkdir(parents=True, exist_ok=True)
        request.report.write_text("partial", encoding="utf-8")
        request.outbox.mkdir(parents=True, exist_ok=True)
        (request.outbox / "contract_审查意见书.md").write_text("partial", encoding="utf-8")
        raise RuntimeError("renderer failed")

    with patch(
        "prismclaw.engine.toolkit.document_review.submit_tool.deliver",
        side_effect=fail_after_writing,
    ):
        result = await SubmitDocumentReviewTool().execute(
            {"source_ref": "att-1", "findings": [_finding()], "review": {}},
            context,
        )
    assert result.is_error
    tool_results = tmp_path / "sessions" / SESSION / "tool_results"
    outbox = tmp_path / "sessions" / SESSION / "outbox"
    assert list(tool_results.glob("review_*")) == []
    assert list(outbox.glob("review_*")) == []


@pytest.mark.asyncio
async def test_failure_preserves_foreign_file_in_job_dir(tmp_path: Path) -> None:
    contract = _real_contract()
    context, _, _ = _context(tmp_path, contract=contract)
    foreign: list[Path] = []

    def fail_with_foreign_file(request: DeliveryRequest) -> None:
        request.report.parent.mkdir(parents=True, exist_ok=True)
        outsider = request.report.parent / "foreign.txt"
        outsider.write_text("do not delete", encoding="utf-8")
        foreign.append(outsider)
        raise RuntimeError("renderer failed")

    with patch(
        "prismclaw.engine.toolkit.document_review.submit_tool.deliver",
        side_effect=fail_with_foreign_file,
    ):
        result = await SubmitDocumentReviewTool().execute(
            {"source_ref": "att-1", "findings": [_finding()], "review": {}},
            context,
        )
    assert result.is_error
    assert foreign[0].read_text(encoding="utf-8") == "do not delete"
    assert foreign[0].parent.is_dir()


def test_identity_qid_uses_catalog_owner_fallback() -> None:
    from prismclaw.engine.execution.capabilities.catalog import (
        RuntimeCatalog,
        SkillCatalogEntry,
    )
    from prismclaw.engine.execution.skills.scope_activation import resolved_skill_qid

    manifest = SkillManifest(
        name="commercial-review-workflow",
        source="expert",
        loaded_from="contract-review",
        file_path=str(
            Path(__file__).resolve().parents[3]
            / ".prismclaw/experts/contract-review/skills/commercial-review-workflow/SKILL.md"
        ),
    )
    entry = SkillCatalogEntry(
        name=manifest.name,
        description="",
        location=manifest.file_path,
        instructions="",
        manifest=manifest,
    )
    assert resolved_skill_qid(entry) == "contract-review:commercial-review-workflow"
    assert RuntimeCatalog(skill_entries=(entry,)).list_skill_entries() == [entry]


@pytest.mark.asyncio
async def test_submit_accepts_bare_identity_with_catalog_owner_fallback(
    tmp_path: Path,
) -> None:
    from prismclaw.engine.execution.capabilities.catalog import (
        RuntimeCatalog,
        SkillCatalogEntry,
    )

    contract = _real_contract()
    context, _, _ = _context(tmp_path, contract=contract)
    skill_path = (
        Path(__file__).resolve().parents[3]
        / ".prismclaw/experts/contract-review/skills/commercial-review-workflow/SKILL.md"
    )
    from prismclaw.schema.agent.domains import SkillSource

    manifest = parse_skill_file(skill_path).model_copy(
        update={"source": SkillSource.EXPERT, "loaded_from": "contract-review"}
    )
    entry = SkillCatalogEntry(
        name=manifest.name,
        description=manifest.description,
        location=manifest.file_path,
        instructions=manifest.body or "",
        manifest=manifest,
    )
    from prismclaw.engine.experts.scope import Scope

    context.capability_catalog = RuntimeCatalog(skill_entries=(entry,))
    context.session_scope = Scope(
        kind="expert",
        owner="contract-review",
        tool_owners=frozenset({"contract-review"}),
    )
    context.invoked_skill_state["active_invocation"]["identities"] = [
        {"name": manifest.name}
    ]

    result = await SubmitDocumentReviewTool().execute(
        {"source_ref": "att-1", "findings": [_finding()], "review": {}},
        context,
    )

    assert not result.is_error, result.content[0].text


@pytest.mark.asyncio
async def test_receipt_rejects_report_path_without_outbox_job_hierarchy(
    tmp_path: Path,
) -> None:
    context, _, verification = await _submit(tmp_path)
    report = tmp_path / verification["report_path"]
    for raw_path in (
        report.name,
        f"outbox/{report.name}",
        f"outbox/other-job/{report.name}",
        f"/{report.name}",
    ):
        forged = {**verification, "report_path": raw_path}
        assert not receipt_valid(
            verification["verifier"],
            forged,
            ReceiptContext(report_path=report, task_spec=context.task_spec),
        )


@pytest.mark.asyncio
async def test_callable_tool_snapshot_is_required_when_assembled(
    tmp_path: Path,
) -> None:
    contract = _real_contract()
    context, _, _ = _context(tmp_path, contract=contract)
    context.callable_tools = frozenset({"other-tool"})

    result = await SubmitDocumentReviewTool().execute(
        {"source_ref": "att-1", "findings": [_finding()], "review": {}},
        context,
    )

    assert result.is_error
    assert "未在当前可执行工具集中" in result.content[0].text
    assert not list((tmp_path / "sessions" / SESSION / "outbox").glob("review_*"))
