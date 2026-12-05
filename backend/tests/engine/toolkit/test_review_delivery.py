import hashlib
import io
import json
import shutil
import subprocess
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from docx import Document
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from prismclaw.engine.toolkit.office import review_delivery as delivery

TEXT = "Buyer shall pay within 30 days after invoice."
CN_CLAUSE = "第4.2条 买方应于收到发票后30日内付款。"
CN_OTHER = "第4.3条 本合同适用中华人民共和国法律。"


def finding(**changes):
    value = {
        "id": "F1", "severity": "high", "clause": "1",
        "anchor": {"quote": TEXT}, "issue": "付款期限过长", "basis": "合同约定",
        "action": "replace", "original_text": "30 days", "recommended_text": "14 days",
        "comment": "建议缩短", "verified": True, "verification_note": "",
    }
    value.update(changes)
    return value


def payload(findings=None):
    """顶层 5 键必须存在；CLI 只消费 findings[]，其余为留档元信息。"""
    return {"schema_version": "1", "source": {"name": "contract"}, "review": {"title": "审查"},
            "findings": [finding()] if findings is None else findings, "summary": {}}


def write_payload(tmp_path, value):
    path = tmp_path / "findings.json"
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


def docx_bytes(paragraphs):
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    output = io.BytesIO()
    doc.save(output)
    return output.getvalue()


def pdf_bytes(text=TEXT):
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream.set_data(f"BT /F1 12 Tf 72 770 Td ({escaped}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def located_item(**changes):
    value = {"id": "F1", "status": "located", "para_id": "0", "page": 0,
             "paragraph_text": TEXT, "quad_points": [72, 782, 300, 782, 72, 770, 300, 770],
             "finding": finding()}
    value.update(changes)
    return value


def run_args(tmp_path, source_name, data, findings, audit_id="audit_test"):
    """按真实 audit job 契约组装：中间产物进 tool_results/<id>/，交付物进 outbox/<id>/。"""
    (tmp_path / source_name).write_bytes(data)
    job = tmp_path / "tool_results" / audit_id
    job.mkdir(parents=True, exist_ok=True)
    findings_path = job / "findings.json"
    findings_path.write_text(json.dumps(payload(findings), ensure_ascii=False), encoding="utf-8")
    return type("Args", (), {
        "source": str(tmp_path / source_name),
        "findings": str(findings_path),
        "outbox": str(tmp_path / "outbox" / audit_id),
        "report": str(job / "apply_report.json"),
        "author": "Reviewer",
    })()


def output(args, name):
    return Path(args.outbox) / name


def report_path(args):
    return Path(args.report)


def resolve(base_bytes, findings, fmt):
    """按格式策略表分派；生产 run() 直接走 handler.resolve，测试复用同一入口。"""
    return delivery._require_format(fmt).resolve(base_bytes, findings)


def test_load_findings_valid(tmp_path):
    assert delivery.load_findings(write_payload(tmp_path, payload()))["findings"][0]["id"] == "F1"


@pytest.mark.parametrize("mutate,message", [
    (lambda f: f.pop("id"), "缺少字段"),
    (lambda f: f.pop("verification_note"), "缺少字段"),
    (lambda f: f.update(severity="critical"), "severity"),
    (lambda f: f.update(action="format"), "action"),
    (lambda f: f.update(original_text="60 days"), "子串"),
    (lambda f: f.update(verified=False), "verification_note"),
    (lambda f: f.update(anchor="not json"), "anchor"),
    (lambda f: f.update(recommended_text=""), "recommended_text"),
    (lambda f: f.update(action="insert", recommended_text=""), "recommended_text"),
    (lambda f: f.update(action="delete", recommended_text="14 days"), "必须留空"),
    (lambda f: f.update(action="comment", comment=""), "comment"),
    (lambda f: f.update(action="comment", original_text="30 days"), "必须留空"),
])
def test_load_findings_invalid(tmp_path, mutate, message):
    item = finding()
    mutate(item)
    with pytest.raises(ValueError, match=message):
        delivery.load_findings(write_payload(tmp_path, payload([item])))


@pytest.mark.parametrize("changes", [
    {"action": "comment", "original_text": "", "recommended_text": ""},
    {"action": "delete", "recommended_text": ""},
    {"action": "replace", "recommended_text": "14 days"},
    {"action": "insert", "recommended_text": "但书："},
])
def test_action_field_contract_valid(tmp_path, changes):
    item = finding(**changes)
    loaded = delivery.load_findings(write_payload(tmp_path, payload([item])))
    assert loaded["findings"][0]["action"] == changes["action"]


def test_format_table_covers_four_inputs():
    assert set(delivery._FORMATS) == {"docx", "pdf", "md", "txt"}
    assert delivery._FORMATS["docx"].suffix == "_审阅修订版.docx"
    assert delivery._FORMATS["pdf"].suffix == "_审阅批注版.pdf"
    assert delivery._FORMATS["md"].suffix == ""
    assert delivery._FORMATS["txt"].suffix == ""


def test_dispatch_rejects_unknown_format():
    with pytest.raises(ValueError, match="不支持的原件格式"):
        resolve(b"x", [finding()], "exe")


def test_resolve_text_quote_states():
    source = (TEXT + "\n" + CN_OTHER).encode()
    assert resolve(source, [finding()], "md")[0]["status"] == "unsupported"
    assert resolve(source, [finding()], "txt")[0]["status"] == "unsupported"
    missing = finding(anchor={"quote": "no such text"})
    assert resolve(source, [missing], "md")[0]["status"] == "not_found"
    duplicated = (TEXT + "\n" + TEXT).encode()
    assert resolve(duplicated, [finding()], "md")[0]["status"] == "ambiguous"
    assert resolve(b"", [finding()], "md")[0]["status"] == "no_text_layer"


def test_docx_anchor_three_states_by_quote():
    duplicated = [{"id": "0", "text": TEXT}, {"id": "1", "text": TEXT}]
    with patch.object(delivery, "_read_paragraphs", return_value=duplicated):
        assert resolve(b"x", [finding()], "docx")[0]["status"] == "ambiguous"
        missing = finding(anchor={"quote": "missing text"})
        assert resolve(b"x", [missing], "docx")[0]["status"] == "not_found"
    unique = [{"id": "0", "text": TEXT}, {"id": "1", "text": "Other clause."}]
    with patch.object(delivery, "_read_paragraphs", return_value=unique):
        item = resolve(b"x", [finding()], "docx")[0]
        assert item["status"] == "located" and item["para_id"] == "0"
    with patch.object(delivery, "_read_paragraphs", return_value=[]):
        assert resolve(b"x", [finding()], "docx")[0]["status"] == "no_text_layer"


def test_real_clause_number_locates_paragraph(tmp_path):
    """回归：clause 填真实条款号时不得把整条 finding 判为 not_found。"""
    f = finding(id="F-001", clause="第4.2条", anchor={"quote": CN_CLAUSE},
                original_text="30日", recommended_text="14日")
    args = run_args(tmp_path, "采购合同.docx", docx_bytes([CN_CLAUSE, CN_OTHER]), [f])
    report = delivery.run(args)
    assert report["applied_inline"] == 1 and report["skipped"] == 0
    assert output(args, "采购合同_审阅修订版.docx").is_file()
    assert output(args, "采购合同_审查意见书.md").is_file()


def test_pdf_anchor_states():
    source = pdf_bytes()
    result = resolve(source, [finding()], "pdf")[0]
    assert result["status"] == "located"
    assert len(result["quad_points"]) == 8
    missing = finding(anchor={"quote": "missing"})
    assert resolve(source, [missing], "pdf")[0]["status"] == "not_found"
    blank = PdfWriter()
    blank.add_blank_page(width=612, height=792)
    output_bytes = io.BytesIO()
    blank.write(output_bytes)
    assert resolve(output_bytes.getvalue(), [finding()], "pdf")[0]["status"] == "no_text_layer"


def test_merge_same_paragraph():
    second = finding(id="F2", action="delete", original_text="invoice",
                     recommended_text="", anchor={"quote": "invoice"})
    items = [located_item(), located_item(id="F2", finding=second)]
    merged = delivery.merge_same_paragraph(items)
    assert len(merged) == 1
    assert merged[0]["search"] == "30 days after invoice"
    assert merged[0]["replaceWith"] == "14 days after "
    assert len({group["ref"] for group in merged}) == 1


def test_merge_conflict_marks_group_ambiguous():
    items = [located_item(), located_item(id="F2",
             finding=finding(id="F2", original_text="30", recommended_text="60"))]
    merged = delivery.merge_same_paragraph(items)
    assert merged[0]["status"] == "ambiguous"
    assert all(item["status"] == "ambiguous" for item in items)


def test_comment_only_group_marked_unsupported():
    """回归：docx 桥不生成 Word 批注，comment 类不得谎报已落痕。"""
    comment = finding(id="F2", action="comment", original_text="", recommended_text="")
    items = [located_item(id="F2", finding=comment)]
    groups = delivery.merge_same_paragraph(items)
    assert groups[0]["status"] == "unsupported"
    assert items[0]["status"] == "unsupported"
    assert delivery.build_docx_deliverable(b"x", groups, "author") is None


def test_all_skipped_never_calls_builder():
    with patch.object(delivery, "build_docx_review_artifact") as builder:
        assert delivery.build_docx_deliverable(b"x", [located_item(status="not_found")], "author") is None
    builder.assert_not_called()


def test_real_docx_deliverable_and_source_unchanged(tmp_path):
    source = docx_bytes([TEXT, "Other clause."])
    groups = delivery.merge_same_paragraph([located_item()])
    artifact = delivery.build_docx_deliverable(source, groups, "Reviewer")
    with zipfile.ZipFile(io.BytesIO(artifact)) as archive:
        xml = archive.read("word/document.xml")
        assert b"w:ins" in xml and b"w:del" in xml
        assert b"w:author" in xml and b"Reviewer" in xml
    assert Document(io.BytesIO(artifact)).paragraphs
    source_path = tmp_path / "source.docx"
    source_path.write_bytes(source)
    before = hashlib.sha256(source_path.read_bytes()).hexdigest()
    delivery.build_docx_deliverable(source_path.read_bytes(), groups, "Reviewer")
    assert hashlib.sha256(source_path.read_bytes()).hexdigest() == before


def test_pdf_deliverable_annotations_and_all_skipped():
    source = pdf_bytes()
    item = resolve(source, [finding()], "pdf")[0]
    artifact = delivery.build_pdf_deliverable(source, [item])
    annots = PdfReader(io.BytesIO(artifact)).pages[0].get("/Annots", [])
    assert len(annots) == 2
    subtypes = [entry.get_object().get("/Subtype") for entry in annots]
    assert "/Highlight" in subtypes and "/Text" in subtypes
    highlight = next(entry.get_object() for entry in annots
                     if entry.get_object().get("/Subtype") == "/Highlight")
    assert "/QuadPoints" in highlight
    assert delivery.build_pdf_deliverable(source, [{"id": "F2", "status": "no_text_layer"}]) is None


def test_run_report_counts_and_opinion(tmp_path):
    findings = [finding(clause="0"), finding(id="F2", action="comment", clause="9", original_text="", recommended_text="")]
    args = run_args(tmp_path, "contract.docx", docx_bytes([TEXT]), findings)
    before = hashlib.sha256((tmp_path / "contract.docx").read_bytes()).hexdigest()
    report = delivery.run(args)
    assert report["total"] == report["applied_inline"] + report["applied_comment"] + report["skipped"] == 2
    assert report["applied_inline"] == 1
    assert report["applied_comment"] == 0
    assert report["skipped"] == 1
    assert json.loads(report_path(args).read_text()) == report
    opinion = output(args, "contract_审查意见书.md").read_text()
    assert "结论" in opinion and "跳过清单" in opinion and "F2" in opinion
    assert hashlib.sha256((tmp_path / "contract.docx").read_bytes()).hexdigest() == before


def test_run_docx_comment_only_never_counts_applied(tmp_path):
    comment = finding(id="F2", action="comment", original_text="", recommended_text="")
    args = run_args(tmp_path, "contract.docx", docx_bytes([TEXT]), [comment])
    report = delivery.run(args)
    assert report["applied_inline"] == 0
    assert report["applied_comment"] == 0
    assert report["skipped"] == 1
    assert not output(args, "contract_审阅修订版.docx").exists()
    opinion = output(args, "contract_审查意见书.md").read_text()
    assert "F2" in opinion and "修订桥不生成 Word 批注" in opinion


def test_run_pdf_end_to_end(tmp_path):
    args = run_args(tmp_path, "contract.pdf", pdf_bytes(), [finding()])
    report = delivery.run(args)
    assert report["applied_inline"] == 1 and report["skipped"] == 0
    pdf_path = output(args, "contract_审阅批注版.pdf")
    assert pdf_path.is_file()
    assert output(args, "contract_审查意见书.md").is_file()
    assert len(PdfReader(io.BytesIO(pdf_path.read_bytes())).pages[0].get("/Annots", [])) == 2


def test_run_pdf_all_skipped_only_opinion(tmp_path):
    args = run_args(tmp_path, "contract.pdf", pdf_bytes(),
                    [finding(anchor={"quote": "no such text"},
                             original_text="such", recommended_text="other")])
    report = delivery.run(args)
    assert report["skipped"] == 1
    assert not output(args, "contract_审阅批注版.pdf").exists()
    assert output(args, "contract_审查意见书.md").is_file()


def test_run_text_only_opinion(tmp_path):
    args = run_args(tmp_path, "粘贴合同.md", (TEXT + "\n" + CN_OTHER).encode(), [finding()])
    report = delivery.run(args)
    assert report["format"] == "md"
    assert report["applied_inline"] == 0 and report["applied_comment"] == 0
    assert report["skipped"] == 1
    assert not output(args, "粘贴合同_审阅修订版.docx").exists()
    assert not output(args, "粘贴合同_审阅批注版.pdf").exists()
    opinion = output(args, "粘贴合同_审查意见书.md").read_text()
    assert "粘贴文本" in opinion and "不生成修订版或批注版" in opinion and "F1" in opinion


def test_run_txt_only_opinion(tmp_path):
    args = run_args(tmp_path, "粘贴合同.txt", TEXT.encode(), [finding()])
    report = delivery.run(args)
    assert report["format"] == "txt" and report["skipped"] == 1
    assert output(args, "粘贴合同_审查意见书.md").is_file()


def test_run_text_never_calls_builders(tmp_path):
    """策略表绑定即契约：md/txt 的 build 必须是 _no_deliverable，而非 docx/pdf builder。"""
    assert delivery._FORMATS["md"].build is delivery._no_deliverable
    assert delivery._FORMATS["txt"].build is delivery._no_deliverable
    assert delivery._FORMATS["md"].resolve is delivery._resolve_text
    assert delivery._FORMATS["docx"].build is delivery._build_docx
    assert delivery._FORMATS["pdf"].build is delivery._build_pdf
    args = run_args(tmp_path, "粘贴合同.md", TEXT.encode(), [finding()])
    delivery.run(args)
    assert not output(args, "粘贴合同_审阅修订版.docx").exists()
    assert not output(args, "粘贴合同_审阅批注版.pdf").exists()


def test_run_unknown_format_rejected(tmp_path):
    args = run_args(tmp_path, "contract.exe", b"x", [finding()])
    with pytest.raises(ValueError, match="不支持的原件格式"):
        delivery.run(args)


def test_audit_job_directories_isolated(tmp_path):
    """同一会话内两次审查：中间产物与最终产物互不覆盖。"""
    first = run_args(tmp_path, "合同.md", TEXT.encode(), [finding()], audit_id="audit_a")
    second = run_args(tmp_path, "合同.md", TEXT.encode(),
                      [finding(id="F2", issue="第二次审查意见")], audit_id="audit_b")
    delivery.run(first)
    delivery.run(second)
    assert first.outbox != second.outbox and report_path(first) != report_path(second)
    first_opinion = output(first, "合同_审查意见书.md").read_text()
    second_opinion = output(second, "合同_审查意见书.md").read_text()
    assert "F1" in first_opinion and "F2" not in first_opinion
    assert "F2" in second_opinion and "第二次审查意见" in second_opinion
    assert json.loads(report_path(first).read_text())["items"][0]["id"] == "F1"
    assert json.loads(report_path(second).read_text())["items"][0]["id"] == "F2"


def test_docx_bridge_dir_locates_runtime_assets():
    """回归：桥资源随后端包定位，不再依赖仓库根与邻居目录名。"""
    from prismclaw.engine.toolkit.office import docx_review_native as native

    bridge_dir = native._BRIDGE_DIR
    assert (bridge_dir / "docx-review-bridge.mjs").is_file()
    assert (bridge_dir / "package.json").is_file()
    assert (bridge_dir / "package-lock.json").is_file()
    assert native._bridge_path() == bridge_dir / "docx-review-bridge.mjs"
    assert native._bridge_cwd() == bridge_dir


def test_docx_bridge_dependencies_importable():
    """桥目录的 ESM 依赖可由 node 从该目录直接解析。"""
    from prismclaw.engine.toolkit.office import docx_review_native as native

    bridge_dir = native._BRIDGE_DIR
    node = shutil.which("node")
    assert node, "node executable not found; install Node.js to run docx bridge tests"
    result = subprocess.run(
        [node, "--input-type=module", "-e", "import('@eigenpal/docx-editor-agents')"],
        cwd=str(bridge_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        f"docx 桥依赖不可导入；请在 {bridge_dir} 下执行 npm ci。"
        f" stderr: {result.stderr.strip()}"
    )
