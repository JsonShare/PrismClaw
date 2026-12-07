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
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    TextStringObject,
)

from prismclaw.engine.toolkit.office import review_delivery as delivery

TEXT = "Buyer shall pay within 30 days after invoice."
CN_CLAUSE = "第4.2条 买方应于收到发票后30日内付款。"
CN_OTHER = "第4.3条 本合同适用中华人民共和国法律。"
TEXT_SECOND = "The governing law is the law of Singapore."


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
    """顶层 5 键必须存在；生成器只消费 findings[]，其余为留档元信息。"""
    return {"schema_version": "1", "source": {"name": "contract"}, "review": {"title": "审查"},
            "findings": [finding()] if findings is None else findings, "summary": {}}


def docx_bytes(paragraphs):
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    output = io.BytesIO()
    doc.save(output)
    return output.getvalue()


def pdf_bytes(*pages):
    """构造测试用 PDF：每个位置参数是一页，页内以换行分行；无参时给一页 TEXT。"""
    writer = PdfWriter()
    for page_text in pages or (TEXT,):
        page = writer.add_blank_page(width=612, height=792)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        ops = ["BT", "/F1 12 Tf", "72 770 Td", "18 TL"]
        for line in page_text.split("\n"):
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({escaped}) Tj T*")
        ops.append("ET")
        stream.set_data(" ".join(ops).encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def with_lang(data, lang="zh-CN"):
    """给原件加文档级 /Lang；只有文档级克隆才能把它带到产物里。"""
    writer = PdfWriter()
    writer.clone_document_from_reader(PdfReader(io.BytesIO(data)))
    writer._root_object[NameObject("/Lang")] = TextStringObject(lang)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def annots_on_page(data, page=0):
    return [entry.get_object()
            for entry in PdfReader(io.BytesIO(data)).pages[page].get("/Annots", [])]


def annot_count(data):
    return sum(len(page.get("/Annots", [])) for page in PdfReader(io.BytesIO(data)).pages)


def pdf_annots(data):
    """按 /NM 索引具名注释；/NM 重复即失败——产物里的身份必须是双射。"""
    index = {}
    for page in PdfReader(io.BytesIO(data)).pages:
        for entry in page.get("/Annots", []):
            annot = entry.get_object()
            name = annot.get("/NM")
            if name is None:
                continue
            assert str(name) not in index, f"/NM 重复: {name}"
            index[str(name)] = annot
    return index


def with_rotation(data, degrees):
    """给首页加 /Rotate；扫描件普遍带旋转，汇总便签要按视觉角点定位。"""
    writer = PdfWriter()
    writer.clone_document_from_reader(PdfReader(io.BytesIO(data)))
    writer.pages[0].rotate(degrees)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _text_of(annot, key):
    """取注释上的文本键；缺键返回空串，避免 str(None) == "None" 把断言骗过去。"""
    value = annot.get(key)
    return "" if value is None else str(value).strip()


def cropbox_of(data, page=0):
    box = PdfReader(io.BytesIO(data)).pages[page].cropbox
    return float(box.left), float(box.bottom), float(box.right), float(box.top)


def located_item(**changes):
    value = {"id": "F1", "status": "located", "para_id": "0", "page": 0,
             "paragraph_text": TEXT, "quad_points": [72, 782, 300, 782, 72, 770, 300, 770],
             "finding": finding()}
    value.update(changes)
    return value


def make_request(tmp_path, source_name, data, findings, audit_id="audit_test"):
    """按真实 audit job 契约组装 DeliveryRequest：报告进 tool_results/<id>/，产物进 outbox/<id>/。"""
    (tmp_path / source_name).write_bytes(data)
    job = tmp_path / "tool_results" / audit_id
    job.mkdir(parents=True, exist_ok=True)
    return delivery.DeliveryRequest(
        source=tmp_path / source_name,
        findings=payload(findings),
        outbox=tmp_path / "outbox" / audit_id,
        report=job / "apply_report.json",
        author="Reviewer",
    )


def output(req, name):
    return Path(req.outbox) / name


def report_path(req):
    return Path(req.report)


def resolve(base_bytes, findings, fmt):
    """按格式策略表分派；生产 deliver() 直接走 handler.resolve，测试复用同一入口。"""
    return delivery._require_format(fmt).resolve(base_bytes, findings)


def test_validate_findings_valid():
    assert delivery.validate_findings(payload())["findings"][0]["id"] == "F1"


@pytest.mark.parametrize("action", ["replace", "delete"])
def test_validate_findings_derives_original_text_from_quote(action):
    item = finding(action=action, recommended_text="" if action == "delete" else "new")
    item.pop("original_text")
    loaded = delivery.validate_findings(payload([item]))
    assert loaded["findings"][0]["original_text"] == TEXT


def test_invalid_original_text_is_item_skip_not_batch_error():
    valid = finding(id="F1")
    invalid = finding(id="F42", original_text="not in quote")
    items = resolve(
        docx_bytes([TEXT]), [valid, invalid], "docx"
    )
    assert [item["status"] for item in items] == ["located", "invalid_original_text"]


def test_one_bad_anchor_does_not_block_other_findings(tmp_path):
    valid = finding(id="F1")
    invalid = finding(id="F42", anchor={"quote": "missing sentence"}, original_text="missing")
    req = make_request(tmp_path, "contract.docx", docx_bytes([TEXT]), [valid, invalid])
    report = delivery.deliver(req)
    assert report["applied_inline"] == 1
    assert report["skipped"] == 1
    assert report["items"][1]["status"] == "not_found"
    assert (req.outbox / "contract_审阅修订版.docx").is_file()


@pytest.mark.parametrize("mutate,message", [
    (lambda f: f.pop("id"), "缺少字段"),
    (lambda f: f.pop("verification_note"), "缺少字段"),
    (lambda f: f.update(severity="critical"), "severity"),
    (lambda f: f.update(action="format"), "action"),
    (lambda f: f.update(action="insert", original_text=""), "original_text"),
    (lambda f: f.update(verified=False), "verification_note"),
    (lambda f: f.update(anchor="not json"), "anchor"),
    (lambda f: f.update(recommended_text=""), "recommended_text"),
    (lambda f: f.update(action="insert", recommended_text=""), "recommended_text"),
    (lambda f: f.update(action="delete", recommended_text="14 days"), "必须留空"),
    (lambda f: f.update(action="comment", comment=""), "comment"),
    (lambda f: f.update(action="comment", original_text="30 days"), "必须留空"),
])
def test_validate_findings_invalid(mutate, message):
    item = finding()
    mutate(item)
    with pytest.raises(ValueError, match=message):
        delivery.validate_findings(payload([item]))


@pytest.mark.parametrize("changes", [
    {"action": "comment", "original_text": "", "recommended_text": ""},
    {"action": "delete", "recommended_text": ""},
    {"action": "replace", "recommended_text": "14 days"},
    {"action": "insert", "recommended_text": "但书："},
])
def test_action_field_contract_valid(changes):
    item = finding(**changes)
    loaded = delivery.validate_findings(payload([item]))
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
    req = make_request(tmp_path, "采购合同.docx", docx_bytes([CN_CLAUSE, CN_OTHER]), [f])
    report = delivery.deliver(req)
    assert report["applied_inline"] == 1 and report["skipped"] == 0
    assert output(req, "采购合同_审阅修订版.docx").is_file()
    assert output(req, "采购合同_审查意见书.md").is_file()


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


def test_merge_keeps_invalid_reason_when_edit_range_misses():
    """编辑范围落在 quote 之外时，该条原因不能被「歧义」覆盖。

    真实解析器产不出这种 item（quote_span 与 quote 由同一份 char_map 算出），
    但 merge_same_paragraph 是公开函数：一旦换算出现偏差，报告必须说「编辑
    范围不匹配」，而不是把它写成「多处命中，无法唯一定位」。
    """
    items = [located_item(quote_span=(0, 5)),
             located_item(id="F2", finding=finding(id="F2"))]
    merged = delivery.merge_same_paragraph(items)
    assert merged[0]["status"] == "ambiguous"
    assert items[0]["status"] == "invalid_original_text", "原因被覆盖成了歧义"
    assert items[1]["status"] == "ambiguous"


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


def test_pdf_annotation_identity_bijection():
    """输入 id 集合 == 产物可解析 id 集合；每张卡片自带配对弹窗，不多不少。"""
    source = pdf_bytes(TEXT + "\n" + TEXT_SECOND)
    # 故意倒序喂入：产物顺序必须由几何决定，不能沿用输入顺序。
    findings = [finding(id="F2", clause="9", anchor={"quote": TEXT_SECOND},
                        original_text="Singapore", recommended_text="the PRC"),
                finding(id="F1")]
    items = resolve(source, findings, "pdf")
    artifact = delivery.build_pdf_deliverable(source, items, author="Reviewer")
    assert artifact is not None
    named = pdf_annots(artifact)
    on_page = [str(annot["/NM"]) for annot in annots_on_page(artifact)
               if annot.get("/Subtype") == "/Highlight"]
    assert on_page == ["F1", "F2"], "同页卡片顺序必须与正文阅读顺序一致"
    assert set(named) == {"F1", "F2"}, "产物 id 必须与输入 id 一一对应"
    assert "/Text" not in {str(annot.get("/Subtype")) for annot in named.values()}
    left, bottom, right, top = cropbox_of(artifact)
    for name, annot in named.items():
        assert str(annot.get("/Subtype")) == "/Highlight"
        # pypdf 的 markup 注释不写 /Type，而 ISO 32000-1 表 164 标为必需。
        assert str(annot.get("/Type")) == "/Annot"
        # 注意：缺键时 str(None) 是 "None"，直接 .strip() 会被骗过去。
        assert _text_of(annot, "/Contents"), f"{name} 的附注为空，侧栏会显示空卡"
        assert str(annot.get("/T")) == "Reviewer"
        assert _text_of(annot, "/Subj"), f"{name} 缺主题，侧栏只显示「无标题」"
        popup = annot["/Popup"].get_object()
        assert str(popup.get("/Subtype")) == "/Popup", f"{name} 缺配对弹窗"
        assert str(popup.get("/Type")) == "/Annot"
        # 弹窗附注单独断言：弹窗没有 /NM，pdf_annots 按 /NM 索引会跳过它。
        assert _text_of(popup, "/Contents"), f"{name} 的弹窗附注为空"
        assert str(popup["/Parent"].get_object().get("/NM")) == name, "弹窗 /Parent 指错父注释"
        # 弹窗丢到页外，阅读器就会自己找位置并拉一条长引线——正是原 bug 的形态。
        px0, py0, px1, py1 = (float(value) for value in popup["/Rect"])
        assert left <= px0 and px1 <= right, f"{name} 的弹窗横向越出 CropBox"
        assert bottom <= py0 and py1 <= top, f"{name} 的弹窗纵向越出 CropBox"
    # 两张 Highlight + 两个 Popup；多出来的那具对象就是孤儿弹窗。
    assert annot_count(artifact) == 2 * len(named)


def test_pdf_highlights_are_printable_and_translucent():
    """所有卡片都要能打印（/F 含 4），高亮要半透明（/CA=0.4）。"""
    source = pdf_bytes()
    artifact = delivery.build_pdf_deliverable(source, resolve(source, [finding()], "pdf"),
                                              author="Reviewer")
    highlight = pdf_annots(artifact)["F1"]
    # 必须是浮点：NumberObject 会把 0.4 截断成 0，高亮整片消失。
    assert isinstance(highlight["/CA"], FloatObject)
    assert highlight["/CA"] == pytest.approx(0.4)
    for page in PdfReader(io.BytesIO(artifact)).pages:
        for entry in page.get("/Annots", []):
            annot = entry.get_object()
            assert int(annot["/F"]) & 4, f"{annot.get('/Subtype')} 缺打印标志"


def test_pdf_geometry_follows_resolve_output():
    """跨行引用拆成每行一个 quad；产物几何回指 resolve() 输出，不另写一份期望。"""
    source = pdf_bytes("Buyer shall pay within\n30 days after invoice.")
    quote = "within 30 days"
    item = resolve(source, [finding(anchor={"quote": quote}, original_text=quote,
                                   recommended_text="within 14 days")], "pdf")[0]
    assert item["status"] == "located"
    assert len(item["quad_points"]) == 16, "跨行引用必须按行拆成两个 quad"
    artifact = delivery.build_pdf_deliverable(source, [item], author="Reviewer")
    annot = pdf_annots(artifact)["F1"]
    assert [float(value) for value in annot["/QuadPoints"]] == pytest.approx(item["quad_points"])
    rect = [float(value) for value in annot["/Rect"]]
    for x, y in zip(item["quad_points"][0::2], item["quad_points"][1::2], strict=True):
        assert rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3], "quad 点必须落在 /Rect 内"
    assert rect[3] - rect[1] > 20, "外接框必须覆盖两行，否则高亮只剩半截"


def test_pdf_pages_and_document_structure_preserved():
    """注释留在各自页；/Lang 不得丢失——丢了就说明走了逐页重建而非文档级克隆。"""
    source = with_lang(pdf_bytes(TEXT, TEXT_SECOND))
    findings = [finding(id="F1"),
                finding(id="F2", clause="9", anchor={"quote": TEXT_SECOND},
                        original_text="Singapore", recommended_text="the PRC")]
    artifact = delivery.build_pdf_deliverable(source, resolve(source, findings, "pdf"),
                                              author="Reviewer")
    reread = PdfReader(io.BytesIO(artifact))
    assert str(reread.trailer["/Root"]["/Lang"]) == "zh-CN"
    assert len(reread.pages) == 2
    page_ids = [[str(annot["/NM"]) for annot in annots_on_page(artifact, page)
                 if annot.get("/Subtype") == "/Highlight"] for page in range(2)]
    assert page_ids == [["F1"], ["F2"]]


def test_pdf_skipped_summary_anchor_inside_cropbox():
    """未定位的意见由汇总便签披露，且便签框不越出 CropBox（否则打印时被裁掉）。"""
    source = pdf_bytes()
    items = resolve(source, [finding(id="F1"),
                             finding(id="F2", anchor={"quote": "missing text"},
                                     original_text="missing", recommended_text="x")], "pdf")
    artifact = delivery.build_pdf_deliverable(source, items, author="Reviewer")
    summaries = [annot for annot in annots_on_page(artifact) if annot.get("/Subtype") == "/Text"]
    assert len(summaries) == 1, "未定位项必须有且仅有一个汇总便签"
    summary = summaries[0]
    assert str(summary["/NM"]) == "__skipped_summary__"
    assert "F2" in str(summary["/Contents"])
    assert "原文片段未在原件中命中" in str(summary["/Contents"])
    # 打印件上必须能看到这条披露：pypdf 的 Text 会写一个 /Flags=0，
    # 而 ISO 32000-2 把打印位定义在 /Flags 上，两个键都要置 4。
    assert int(summary["/F"]) & 4
    assert int(summary["/Flags"]) & 4
    assert str(summary["/Type"]) == "/Annot"
    left, bottom, right, top = cropbox_of(artifact)
    x0, y0, x1, y1 = (float(value) for value in summary["/Rect"])
    assert left <= x0 < x1 <= right and bottom <= y0 < y1 <= top


@pytest.mark.parametrize("items", [
    [{"id": "F1", "status": "no_text_layer"}],
    [{"id": "F1", "status": "located", "quad_points": []}],
])
def test_pdf_deliverable_none_without_geometry(items):
    """没有可落痕几何时返回 None，不能交付一个空白批注版。"""
    assert delivery.build_pdf_deliverable(pdf_bytes(), items, author="Reviewer") is None


def test_pdf_located_without_geometry_is_disclosed_not_silently_dropped():
    """located 但几何为空：画不出高亮，就必须出现在跳过清单里。

    曾经两套谓词分叉——build 按「located 且有几何」画，跳过清单按
    「status != located」收——这条两边都不出现：正文没痕、便签不提，报告里
    却照样算作已落痕。
    """
    artifact = delivery.build_pdf_deliverable(
        pdf_bytes(),
        [located_item(quad_points=[]), located_item(id="F2", finding=finding(id="F2"))],
        author="Reviewer",
    )
    highlights = [str(annot.get("/NM")) for annot in annots_on_page(artifact)
                  if annot.get("/Subtype") == "/Highlight"]
    assert highlights == ["F2"], "空几何的条目不得画高亮"
    summary = next(annot for annot in annots_on_page(artifact)
                   if annot.get("/Subtype") == "/Text")
    assert "F1" in _text_of(summary, "/Contents"), "空几何的条目必须进跳过清单"
    assert "已定位但无可用几何" in _text_of(summary, "/Contents"), "披露必须说清原因"


def test_pdf_original_text_mismatch_still_highlights():
    """PDF 不消费 original_text，就不该因它判跳过。

    那条「original_text 必须是 quote 子串」是为 DOCX 找替换区间而设的。曾经
    PDF 也走它：一条已精确定位的意见既不落痕，又被汇总便签写成「未能精确定位」。
    """
    source = pdf_bytes()
    items = resolve(source, [finding(original_text="thirty (30) days")], "pdf")
    assert [item["status"] for item in items] == ["located"]
    artifact = delivery.build_pdf_deliverable(source, items, author="Reviewer")
    highlights = [str(annot.get("/NM")) for annot in annots_on_page(artifact)
                  if annot.get("/Subtype") == "/Highlight"]
    assert highlights == ["F1"]
    assert not [annot for annot in annots_on_page(artifact)
                if annot.get("/Subtype") == "/Text"], "落痕成功时不应出现跳过便签"


def test_pdf_unreadable_original_reports_unparseable():
    """加密/损坏的原件必须报「原件无法解析」。

    报成「请修正 findings 后重新提交」，用户会照着错的方向反复改 findings，
    而 findings 完全没问题。
    """
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt("s3cret")
    buffer = io.BytesIO()
    writer.write(buffer)
    for data in (buffer.getvalue(), b"%PDF-1.7 not really a pdf", b""):
        with pytest.raises(delivery.FindingsError, match="无法解析"):
            resolve(data, [finding()], "pdf")


@pytest.mark.parametrize("fmt", ["docx", "pdf", "md", "txt"])
def test_opinion_conclusion_uses_the_format_table(fmt):
    """意见书结论段直接取 _Format.delivery_note。

    格式语义曾分散在三张按格式并行的表里（策略 / 交付说明 / 产物形态），加一种
    格式必漏一张；这里钉住「说话的那一处」就是表里那一行。
    """
    report = {"format": fmt, "total": 1, "applied_inline": 0, "applied_comment": 0,
              "skipped": 1, "source_sha256": "0" * 64, "items": []}
    assert delivery._require_format(fmt).delivery_note in delivery.render_opinion(
        [finding()], report)


@pytest.mark.parametrize("box,highlight", [
    ((0.0, 0.0, 612.0, 792.0), (72.0, 700.0, 300.0, 712.0)),    # 常规：放右
    ((0.0, 0.0, 612.0, 792.0), (560.0, 700.0, 596.0, 712.0)),   # 贴右边缘：翻左
    ((0.0, 0.0, 200.0, 300.0), (150.0, 200.0, 190.0, 212.0)),   # 窄页：宽度要收缩
    ((0.0, 0.0, 612.0, 90.0), (100.0, 40.0, 300.0, 60.0)),      # 矮页：高度要收缩
    ((0.0, 0.0, 612.0, 792.0), (72.0, 100.0, 300.0, 740.0)),    # 超高引用：高度要封顶
    # 被裁剪的不可见文字：高亮锚点落在 CropBox 之外，弹窗仍必须留在页内。
    ((0.0, 0.0, 612.0, 792.0), (606.0, 700.0, 640.0, 712.0)),
    # 整段落在右边界之外：此时「翻到高亮左侧」也救不回来（x1 = 620 - 4），
    # 只有横向夹取能把它拉回页内。
    ((0.0, 0.0, 612.0, 792.0), (620.0, 700.0, 660.0, 712.0)),
])
def test_popup_rect_stays_inside_page(box, highlight):
    """弹窗越界，阅读器就自己择位并拉一条长引线——正是本重构要消灭的形态。"""
    x0, y0, x1, y1 = delivery._popup_rect(highlight, box)
    assert box[0] <= x0 < x1 <= box[2], "弹窗横向越出页面"
    assert box[1] <= y0 < y1 <= box[3], "弹窗纵向越出页面"


def test_findings_id_cannot_use_reserved_prefix():
    """双下划线前缀留给内部哨兵，否则会与汇总便签的 /NM 撞名、对账时丢一条。"""
    with pytest.raises(ValueError, match="保留前缀"):
        delivery.validate_findings(payload([finding(id="__skipped_summary__")]))


class _CharBoxes:
    """只实现 get_charbox 的最小桩：分行分段是纯几何问题，不需要真 PDF。"""

    def __init__(self, boxes):
        self._boxes = boxes

    def get_charbox(self, index):
        return self._boxes[index]


def _line(top, count, start=72.0, step=6.0, height=11.0, drift=0.0):
    return [(start + index * step, top - index * drift,
             start + (index + 1) * step, top + height - index * drift)
            for index in range(count)]


def test_quad_from_hit_groups_by_adjacency():
    """分段必须看相邻字符：基线倾斜与同基线大空隙都不能误拆误并。"""
    tilted = _line(700.0, 40, drift=0.27)
    assert len(delivery._quad_from_hit(_CharBoxes(tilted), 0, 40)) == 8, "倾斜基线不得裂成多段"
    two_blocks = _line(700.0, 10) + _line(700.0, 10, start=400.0)
    assert len(delivery._quad_from_hit(_CharBoxes(two_blocks), 0, 20)) == 16, "同一行两栏必须断开"
    two_lines = _line(700.0, 10) + _line(678.0, 10)
    assert len(delivery._quad_from_hit(_CharBoxes(two_lines), 0, 20)) == 16, "跨行必须分段"


@pytest.mark.parametrize("rotation,quadrant", [
    (0, (1, 1)), (90, (-1, 1)), (180, (-1, -1)), (270, (1, -1)),
])
def test_corner_icon_follows_page_rotation(rotation, quadrant):
    """页旋转后视觉右上角变了；算错角会把汇总便签放到页外，跳过披露就没人看见。"""
    source = with_rotation(pdf_bytes(), rotation)
    artifact = delivery.build_pdf_deliverable(
        source, [located_item(), {"id": "F2", "status": "not_found"}], author="Reviewer")
    summary = next(annot for annot in annots_on_page(artifact)
                   if annot.get("/Subtype") == "/Text")
    x0, y0, x1, y1 = (float(value) for value in summary["/Rect"])
    left, bottom, right, top = cropbox_of(artifact)
    assert left <= x0 < x1 <= right and bottom <= y0 < y1 <= top, "汇总便签不得越出页面"
    middle = ((x0 + x1) / 2, (y0 + y1) / 2)
    actual = (1 if middle[0] > (left + right) / 2 else -1,
              1 if middle[1] > (bottom + top) / 2 else -1)
    assert actual == quadrant, f"rotation={rotation} 的汇总便签应落在视觉右上角"


@pytest.mark.parametrize("action,extra,expected", [
    ("delete", {"recommended_text": ""}, "删除本句"),
    ("insert", {"original_text": "30 days", "recommended_text": "14 days"}, "增加「14 days」"),
    ("replace", {}, "14 days"),
    ("comment", {"original_text": "", "recommended_text": ""}, "建议缩短"),
])
def test_suggestion_text_never_empty(action, extra, expected):
    """意见书与卡片共用这份文案；delete 的 recommended_text 被契约强制为空。"""
    assert delivery._suggestion_text(finding(action=action, **extra)) == expected


def test_run_report_counts_and_opinion(tmp_path):
    findings = [finding(clause="0"), finding(id="F2", action="comment", clause="9", original_text="", recommended_text="")]
    req = make_request(tmp_path, "contract.docx", docx_bytes([TEXT]), findings)
    before = hashlib.sha256((tmp_path / "contract.docx").read_bytes()).hexdigest()
    report = delivery.deliver(req)
    assert report["total"] == report["applied_inline"] + report["applied_comment"] + report["skipped"] == 2
    assert report["applied_inline"] == 1
    assert report["applied_comment"] == 0
    assert report["skipped"] == 1
    assert json.loads(report_path(req).read_text()) == report
    opinion = output(req, "contract_审查意见书.md").read_text()
    assert "结论" in opinion and "跳过清单" in opinion and "F2" in opinion
    assert hashlib.sha256((tmp_path / "contract.docx").read_bytes()).hexdigest() == before


def test_run_docx_comment_only_never_counts_applied(tmp_path):
    comment = finding(id="F2", action="comment", original_text="", recommended_text="")
    req = make_request(tmp_path, "contract.docx", docx_bytes([TEXT]), [comment])
    report = delivery.deliver(req)
    assert report["applied_inline"] == 0
    assert report["applied_comment"] == 0
    assert report["skipped"] == 1
    assert not output(req, "contract_审阅修订版.docx").exists()
    opinion = output(req, "contract_审查意见书.md").read_text()
    assert "F2" in opinion and "修订桥不生成 Word 批注" in opinion


def test_run_pdf_end_to_end(tmp_path):
    req = make_request(tmp_path, "contract.pdf", pdf_bytes(), [finding()])
    report = delivery.deliver(req)
    assert report["applied_inline"] == 1 and report["skipped"] == 0
    pdf_path = output(req, "contract_审阅批注版.pdf")
    assert pdf_path.is_file()
    assert output(req, "contract_审查意见书.md").is_file()
    artifact = pdf_path.read_bytes()
    assert report["artifact_kind"] == "highlight"
    assert report["artifact_sha256"] == hashlib.sha256(artifact).hexdigest()
    assert set(pdf_annots(artifact)) == {"F1"}


def test_run_pdf_all_skipped_only_opinion(tmp_path):
    req = make_request(tmp_path, "contract.pdf", pdf_bytes(),
                    [finding(anchor={"quote": "no such text"},
                             original_text="such", recommended_text="other")])
    report = delivery.deliver(req)
    assert report["skipped"] == 1
    assert report["artifact_kind"] == "none", "没有产物就不能声称落了高亮"
    assert not output(req, "contract_审阅批注版.pdf").exists()
    assert output(req, "contract_审查意见书.md").is_file()


def test_run_text_only_opinion(tmp_path):
    req = make_request(tmp_path, "粘贴合同.md", (TEXT + "\n" + CN_OTHER).encode(), [finding()])
    report = delivery.deliver(req)
    assert report["format"] == "md"
    assert report["applied_inline"] == 0 and report["applied_comment"] == 0
    assert report["skipped"] == 1
    assert not output(req, "粘贴合同_审阅修订版.docx").exists()
    assert not output(req, "粘贴合同_审阅批注版.pdf").exists()
    opinion = output(req, "粘贴合同_审查意见书.md").read_text()
    assert "粘贴文本" in opinion and "不生成修订版或批注版" in opinion and "F1" in opinion


def test_run_txt_only_opinion(tmp_path):
    req = make_request(tmp_path, "粘贴合同.txt", TEXT.encode(), [finding()])
    report = delivery.deliver(req)
    assert report["format"] == "txt" and report["skipped"] == 1
    assert output(req, "粘贴合同_审查意见书.md").is_file()


def test_run_text_never_calls_builders(tmp_path):
    """策略表绑定即契约：md/txt 的 build 必须是 _no_deliverable，而非 docx/pdf builder。"""
    assert delivery._FORMATS["md"].build is delivery._no_deliverable
    assert delivery._FORMATS["txt"].build is delivery._no_deliverable
    assert delivery._FORMATS["md"].resolve is delivery._resolve_text
    assert delivery._FORMATS["docx"].build is delivery._build_docx
    assert delivery._FORMATS["pdf"].build is delivery.build_pdf_deliverable
    req = make_request(tmp_path, "粘贴合同.md", TEXT.encode(), [finding()])
    delivery.deliver(req)
    assert not output(req, "粘贴合同_审阅修订版.docx").exists()
    assert not output(req, "粘贴合同_审阅批注版.pdf").exists()


def test_run_unknown_format_rejected(tmp_path):
    req = make_request(tmp_path, "contract.exe", b"x", [finding()])
    with pytest.raises(ValueError, match="不支持的原件格式"):
        delivery.deliver(req)


def test_audit_job_directories_isolated(tmp_path):
    """同一会话内两次审查：中间产物与最终产物互不覆盖。"""
    first = make_request(tmp_path, "合同.md", TEXT.encode(), [finding()], audit_id="audit_a")
    second = make_request(tmp_path, "合同.md", TEXT.encode(),
                      [finding(id="F2", issue="第二次审查意见")], audit_id="audit_b")
    delivery.deliver(first)
    delivery.deliver(second)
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
