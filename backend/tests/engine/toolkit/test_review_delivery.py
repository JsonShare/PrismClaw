import ctypes
import hashlib
import io
import json
import math
import shutil
import subprocess
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from docx import Document
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    RectangleObject,
    TextStringObject,
)

from prismclaw.engine.toolkit.office import review_delivery as delivery
from tests.engine.document import pdf_layout_probe as _pdf_probe

TEXT = "Buyer shall pay within 30 days after invoice."
CN_CLAUSE = "第4.2条 买方应于收到发票后30日内付款。"
CN_OTHER = "第4.3条 本合同适用中华人民共和国法律。"
TEXT_SECOND = "The governing law is the law of Singapore."


def finding(**changes):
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
        "comment": "建议缩短",
        "verified": True,
        "verification_note": "",
    }
    value.update(changes)
    return value


def payload(findings=None):
    """留档 envelope；生成器只消费 findings[]，source 由 deliver 重新填写。"""
    return {
        "schema_version": "document-review-v1",
        "source": {"name": "contract"},
        "review": {"title": "审查"},
        "findings": [finding()] if findings is None else findings,
        "summary": {},
    }


PRESENTATION = {
    "report": {
        "title": "合同审查意见书",
        "filename_suffix": "_审查意见书.md",
        "source_note": "测试来源说明",
        "disclaimer": "测试免责声明",
        "fields": [
            {"key": "clause", "label": "条款"},
            {"key": "basis", "label": "依据"},
        ],
    },
    "annotation": {
        "badge_field": "severity",
        "labels": {"high": "高风险", "medium": "中风险", "low": "低风险"},
        "colors": {"high": "ff0000", "medium": "ff9f1c", "low": "ffd92f"},
        "context_fields": ["clause"],
        "footer": "AI 辅助生成，仅供执业参考",
    },
}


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
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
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


def tilted_pdf_bytes(angle: float, text: str = TEXT) -> bytes:
    """Single-line PDF with a rotated text matrix, not a rotated page /Rotate."""
    source = pdf_bytes(text)
    writer = PdfWriter()
    writer.clone_document_from_reader(PdfReader(io.BytesIO(source)))
    page = writer.pages[0]
    cosine, sine = math.cos(angle), math.sin(angle)
    stream = DecodedStreamObject()
    escaped = text.replace("(", "\\(").replace(")", "\\)")
    stream.set_data(
        f"q {cosine:.9f} {sine:.9f} {-sine:.9f} {cosine:.9f} 72 700 cm "
        f"BT /F1 12 Tf ({escaped}) Tj ET Q".encode()
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def unicode_pdf_bytes(text: str) -> bytes:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    if "STSong-Light" not in pdfmetrics.getRegisteredFontNames():
        # ReportLab's Asian font support uses standard CID fonts and does not
        # depend on a host-installed Unicode TTF or platform-specific path.
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light", isVertical=False))
    output = io.BytesIO()
    pdf = canvas.Canvas(output)
    pdf.setFont("STSong-Light", 12)
    pdf.drawString(72, 720, text)
    pdf.save()
    return output.getvalue()


def image_only_pdf_bytes() -> bytes:
    from PIL import Image, ImageDraw
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    image = Image.new("RGB", (320, 120), "white")
    ImageDraw.Draw(image).text((20, 45), "scanned contract", fill="black")
    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=(612, 792))
    pdf.drawImage(ImageReader(image), 72, 650, width=320, height=120)
    pdf.save()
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
    return [
        entry.get_object() for entry in PdfReader(io.BytesIO(data)).pages[page].get("/Annots", [])
    ]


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
    value = {
        "id": "F1",
        "status": "located",
        "para_id": "0",
        "page": 0,
        "paragraph_text": TEXT,
        "quad_points": [72, 782, 300, 782, 72, 770, 300, 770],
        "finding": finding(),
    }
    value.update(changes)
    if "edit_span" not in value and value["status"] == "located":
        text = value["paragraph_text"]
        mapper = delivery.TextMap.build(text)
        original = delivery._normalize(value["finding"]["original_text"])
        hits = mapper.find_all(original)
        if len(hits) == 1:
            value["edit_span"] = mapper.source_span(*hits[0])
    return value


def make_request(tmp_path, source_name, data, findings, audit_id="audit_test"):
    """按 audit job 契约组装请求：报告进 tool_results，产物进 outbox。"""
    (tmp_path / source_name).write_bytes(data)
    job = tmp_path / "tool_results" / audit_id
    job.mkdir(parents=True, exist_ok=True)
    return delivery.DeliveryRequest(
        source=tmp_path / source_name,
        findings=payload(findings),
        outbox=tmp_path / "outbox" / audit_id,
        report=job / "apply_report.json",
        source_path=f"sessions/{tmp_path.name}/inbox/{source_name}",
        author="Reviewer",
        presentation=PRESENTATION,
        report_suffix=PRESENTATION["report"]["filename_suffix"],
    )


def output(req, name):
    return Path(req.outbox) / name


def report_path(req):
    return Path(req.report)


def resolve(base_bytes, findings, fmt):
    """按格式策略表分派；生产 deliver() 直接走 handler.resolve，测试复用同一入口。"""
    return delivery._require_format(fmt).resolve(base_bytes, findings)


def test_invalid_original_text_is_item_skip_not_batch_error():
    valid = finding(id="F1")
    invalid = finding(id="F42", original_text="not in quote")
    items = resolve(docx_bytes([TEXT]), [valid, invalid], "docx")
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


def doc(paragraphs, unsupported_texts=()):
    return delivery.DocumentText(paragraphs=paragraphs, unsupported_texts=tuple(unsupported_texts))


def test_docx_anchor_three_states_by_quote():
    duplicated = doc([{"id": "0", "text": TEXT}, {"id": "1", "text": TEXT}])
    with patch.object(delivery, "_read_paragraphs", return_value=duplicated):
        assert resolve(b"x", [finding()], "docx")[0]["status"] == "ambiguous"
        missing = finding(anchor={"quote": "missing text"})
        assert resolve(b"x", [missing], "docx")[0]["status"] == "not_found"
    unique = doc([{"id": "0", "text": TEXT}, {"id": "1", "text": "Other clause."}])
    with patch.object(delivery, "_read_paragraphs", return_value=unique):
        item = resolve(b"x", [finding()], "docx")[0]
        assert item["status"] == "located" and item["para_id"] == "0"
    with patch.object(delivery, "_read_paragraphs", return_value=doc([])):
        assert resolve(b"x", [finding()], "docx")[0]["status"] == "no_text_layer"


def test_docx_counts_all_hits_not_one_per_paragraph():
    paragraphs = doc(
        [
            {"id": "0", "text": "same quote once"},
            {"id": "1", "text": "same quote twice and same quote again"},
        ]
    )
    f = finding(anchor={"quote": "same quote"}, original_text="same quote")
    with patch.object(delivery, "_read_paragraphs", return_value=paragraphs):
        item = resolve(b"x", [f], "docx")[0]
    assert item["status"] == "ambiguous"
    assert item["hit_count"] == 3 and item["para_id"] is None


def test_docx_counts_overlapping_hits():
    paragraphs = doc([{"id": "0", "text": "aaaa"}])
    f = finding(anchor={"quote": "aa"}, original_text="aa")
    with patch.object(delivery, "_read_paragraphs", return_value=paragraphs):
        item = resolve(b"x", [f], "docx")[0]
    assert item["status"] == "ambiguous" and item["hit_count"] == 3


def test_docx_in_paragraph_hit_wins_over_accidental_cross_paragraph_join():
    paragraphs = doc(
        [
            {"id": "0", "text": "xxab"},
            {"id": "1", "text": "cd"},
            {"id": "2", "text": "abcd"},
        ]
    )
    f = finding(anchor={"quote": "abcd"}, original_text="abcd")
    with patch.object(delivery, "_read_paragraphs", return_value=paragraphs):
        item = resolve(b"x", [f], "docx")[0]
    assert item["status"] == "located" and item["hit_count"] == 1


def test_docx_hit_count_includes_unsupported_story():
    paragraphs = doc(
        [{"id": "0", "text": "same quote"}],
        unsupported_texts=["same quote"],
    )
    f = finding(anchor={"quote": "same quote"}, original_text="same quote")
    with patch.object(delivery, "_read_paragraphs", return_value=paragraphs):
        item = resolve(b"x", [f], "docx")[0]
    assert item["status"] == "ambiguous" and item["hit_count"] == 2


def test_docx_cross_paragraph_header_is_unsupported_story():
    paragraphs = doc([{"id": "0", "text": "body"}], unsupported_texts=["header", "secret"])
    f = finding(anchor={"quote": "headersecret"}, original_text="headersecret")
    with patch.object(delivery, "_read_paragraphs", return_value=paragraphs):
        item = resolve(b"x", [f], "docx")[0]
    assert item["status"] == "unsupported_story" and item["hit_count"] == 0


def test_docx_cross_paragraph_and_unsupported_story_are_explicit():
    cross = finding(anchor={"quote": "first\nsecond"}, original_text="first\nsecond")
    with patch.object(delivery, "_read_paragraphs", return_value=doc([])):
        item = resolve(b"x", [cross], "docx")[0]
    assert item["status"] == "unsupported_cross_paragraph"

    paragraphs = doc([{"id": "0", "text": "body"}], unsupported_texts=["header secret"])
    header_only = finding(anchor={"quote": "header secret"}, original_text="header secret")
    with patch.object(delivery, "_read_paragraphs", return_value=paragraphs):
        item = resolve(b"x", [header_only], "docx")[0]
    assert item["status"] == "unsupported_story"


def resolved_docx_items(text, findings):
    """走真实 resolve（仅替换 DOCX 包读取），禁止测试手搓 edit_span。"""
    document = doc([{"id": "0", "text": text}])
    with patch.object(delivery, "_read_paragraphs", return_value=document):
        return resolve(b"x", findings, "docx")


def test_docx_original_text_must_be_unique_inside_unique_quote():
    text = "Payment: aa; original outside aa."
    f = finding(anchor={"quote": "Payment: aa;"}, original_text="aa", recommended_text="bb")
    item = resolved_docx_items(text, [f])[0]
    assert item["status"] == "located"
    assert item["edit_span"] == (9, 11)

    repeated = finding(
        anchor={"quote": "Payment: aa and aa."}, original_text="aa", recommended_text="bb"
    )
    item = resolved_docx_items("Payment: aa and aa.", [repeated])[0]
    assert item["status"] == "ambiguous"
    assert "edit_span" not in item


def test_partial_grapheme_hit_counts_across_paragraphs():
    paragraphs = doc(
        [
            {"id": "0", "text": "f"},
            {"id": "1", "text": "ﬁ"},
        ]
    )
    f = finding(anchor={"quote": "f"}, original_text="f", recommended_text="X")
    with patch.object(delivery, "_read_paragraphs", return_value=paragraphs):
        item = resolve(b"x", [f], "docx")[0]
    assert item["status"] == "ambiguous" and item["hit_count"] == 2
    assert item["para_id"] is None


def test_original_text_trailing_space_is_part_of_delete_span():
    text = "Pay 30 days  after invoice."
    f = finding(
        action="delete",
        anchor={"quote": "30 days  after invoice"},
        original_text="30 days ",
        recommended_text="",
    )
    item = resolved_docx_items(text, [f])[0]
    assert item["status"] == "located"
    assert item["edit_span"] == (4, 12)
    operation = delivery.build_docx_operations([item])[0]
    assert operation["search"] == "30 days "


def test_merge_rejects_ambiguous_bridge_search_outside_quote():
    """quote 外的同词不能被桥误当成替换目标；无法带偏移时必须跳过。"""
    text = "30 days elsewhere. Payment within 30 days."
    f = finding(
        anchor={"quote": "Payment within 30 days."},
        original_text="30 days",
        recommended_text="14 days",
    )
    items = resolved_docx_items(text, [f])
    operations = delivery.build_docx_operations(items)
    assert operations == []
    assert items[0]["status"] == "ambiguous"


def test_docx_normalization_maps_fullwidth_and_whitespace_to_raw_span():
    text = "付款：３０　日内支付。"
    f = finding(
        anchor={"quote": "付款:30日内支付。"}, original_text="30日", recommended_text="１４日"
    )
    items = resolved_docx_items(text, [f])
    assert items[0]["status"] == "located"
    assert items[0]["quote_span"] == (0, len(text))
    assert items[0]["edit_span"] == (3, 7)
    operations = delivery.build_docx_operations(items)
    assert operations[0]["search"] == "３０　日"
    assert operations[0]["replaceWith"] == "１４日"


@pytest.mark.parametrize(
    "text,quote,original",
    [
        ("编号 ﬁ 合同", "编号 fi 合同", "f"),
        ("编号 ㈱ 合同", "编号 (株) 合同", "("),
    ],
)
def test_docx_expanded_grapheme_cannot_be_partially_edited(text, quote, original):
    f = finding(anchor={"quote": quote}, original_text=original, recommended_text="X")
    item = resolved_docx_items(text, [f])[0]
    assert item["status"] == "invalid_original_text"
    assert "edit_span" not in item


@pytest.mark.parametrize(
    "text,quote,original,expected_span",
    [
        ("编号 ﬁ 合同", "编号 fi 合同", "fi", (3, 4)),
        ("编号 ㈱ 合同", "编号 (株) 合同", "(株)", (3, 4)),
    ],
)
def test_docx_whole_expanded_grapheme_maps_to_raw_character(text, quote, original, expected_span):
    f = finding(anchor={"quote": quote}, original_text=original, recommended_text="X")
    item = resolved_docx_items(text, [f])[0]
    assert item["status"] == "located"
    assert item["edit_span"] == expected_span


def test_docx_quote_cannot_split_expanded_grapheme():
    f = finding(anchor={"quote": "编号 f"}, original_text="编号 f", recommended_text="编号 X")
    item = resolved_docx_items("编号 ﬁ", [f])[0]
    assert item["status"] == "unsupported" and item["hit_count"] == 1


def test_docx_composed_graphemes_match_without_splitting():
    text = "Cafe\u0301 30 days"
    f = finding(
        anchor={"quote": "Café 30 days"}, original_text="30 days", recommended_text="14 days"
    )
    item = resolved_docx_items(text, [f])[0]
    assert item["status"] == "located"
    assert item["quote_span"] == (0, len(text))
    assert item["edit_span"] == (6, len(text))


def test_insert_is_before_original_text():
    text = "Payment within 30 days."
    f = finding(
        action="insert",
        anchor={"quote": "30 days"},
        original_text="30 days",
        recommended_text="approximately ",
    )
    items = resolved_docx_items(text, [f])
    operations = delivery.build_docx_operations(items)
    assert operations == [
        {
            "op": "insert_before",
            "ref": "0",
            "search": "30 days",
            "insertText": "approximately ",
            "findingId": "F1",
        }
    ]


def test_real_resolve_multiple_edits_emit_one_small_operation_each():
    text = "Buyer pays 30 days after invoice; governing law is Singapore."
    first = finding(
        id="F1",
        anchor={"quote": "Buyer pays 30 days after invoice"},
        original_text="30 days",
        recommended_text="14 days",
    )
    second = finding(
        id="F2",
        anchor={"quote": "governing law is Singapore"},
        original_text="Singapore",
        recommended_text="PRC",
    )
    items = resolved_docx_items(text, [first, second])
    assert [item["status"] for item in items] == ["located", "located"]
    operations = delivery.build_docx_operations(items)
    assert [(op["search"], op["replaceWith"]) for op in operations] == [
        ("Singapore", "PRC"),
        ("30 days", "14 days"),
    ]


def _revision_texts(xml, tag):
    from xml.etree import ElementTree as ET

    root = ET.fromstring(xml)
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    text_tag = f"{w}delText" if tag == "del" else f"{w}t"
    return [
        "".join(node.text or "" for node in revision.iter(text_tag))
        for revision in root.iter(f"{w}{tag}")
    ]


def _accepted_text(xml):
    from xml.etree import ElementTree as ET

    root = ET.fromstring(xml)
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    lines = []
    for paragraph in root.iter(f"{w}p"):
        chunks = []
        # w:t 不会出现在 w:del 内（删除文本使用 w:delText）；按标签
        # 收集即可避免把已删除文本当成接受后的正文。
        for node in paragraph.iter(f"{w}t"):
            if node.text:
                chunks.append(node.text)
        if chunks:
            lines.append("".join(chunks))
    return lines


def _rejected_text(xml):
    from xml.etree import ElementTree as ET

    root = ET.fromstring(xml)
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for deleted in list(root.iter(f"{w}del")):
        for node in deleted.iter(f"{w}delText"):
            node.tag = f"{w}t"
        parent = next(parent for parent in root.iter() if deleted in list(parent))
        index = list(parent).index(deleted)
        for child in list(deleted):
            parent.insert(index, child)
            index += 1
        parent.remove(deleted)
    for inserted in list(root.iter(f"{w}ins")):
        parent = next(parent for parent in root.iter() if inserted in list(parent))
        parent.remove(inserted)
    return ["".join(node.text or "" for node in p.iter(f"{w}t")) for p in root.iter(f"{w}p")]


def test_real_docx_multiple_revisions_keep_context_and_formatting():
    text = "Buyer pays 30 days after invoice; governing law is Singapore."
    first = finding(
        id="F1", anchor={"quote": "30 days"}, original_text="30 days", recommended_text="14 days"
    )
    second = finding(
        id="F2", anchor={"quote": "Singapore"}, original_text="Singapore", recommended_text="PRC"
    )
    source = docx_bytes([text])
    items = resolved_docx_items(text, [first, second])
    artifact = delivery.build_docx_deliverable(
        source, delivery.build_docx_operations(items), "Reviewer"
    )
    assert artifact is not None
    with zipfile.ZipFile(io.BytesIO(artifact)) as archive:
        xml = archive.read("word/document.xml").decode()
    assert sorted(_revision_texts(xml, "del")) == ["30 days", "Singapore"]
    assert sorted(_revision_texts(xml, "ins")) == ["14 days", "PRC"]
    assert "after invoice; governing law is " in xml


def test_real_docx_insert_before_has_no_deletion():
    text = "Payment within 30 days."
    f = finding(
        action="insert",
        anchor={"quote": "30 days"},
        original_text="30 days",
        recommended_text="approximately ",
    )
    source = docx_bytes([text])
    items = resolved_docx_items(text, [f])
    artifact = delivery.build_docx_deliverable(
        source, delivery.build_docx_operations(items), "Reviewer"
    )
    assert artifact is not None
    with zipfile.ZipFile(io.BytesIO(artifact)) as archive:
        xml = archive.read("word/document.xml")
    assert _revision_texts(xml, "del") == []
    assert _revision_texts(xml, "ins") == ["approximately "]
    assert _accepted_text(xml)[0] == text.replace("30 days", "approximately 30 days")
    assert _rejected_text(xml)[0] == text


def test_real_docx_delete_leaves_no_empty_insertion():
    """回归：delete 只落删除修订，不得残留空 <w:ins>（曾把 pending_changes 虚增为 2）。"""
    raw = finding(action="delete")
    raw.pop("recommended_text")
    source = docx_bytes([TEXT])
    items = resolved_docx_items(TEXT, [raw])
    result = delivery.build_docx_review_artifact(
        source, delivery.build_docx_operations(items), author="Reviewer"
    )
    assert result.pending_changes == 1
    with zipfile.ZipFile(io.BytesIO(result.review_docx_bytes)) as archive:
        xml = archive.read("word/document.xml").decode()
    assert "<w:ins" not in xml
    assert _revision_texts(xml, "del") == ["30 days"]
    assert _accepted_text(xml)[0] == TEXT.replace("30 days", "")


def test_real_docx_multiline_revision_splits_into_breaks():
    """回归：修订文本内的换行/制表必须落成 <w:br/>/<w:tab>；字面 \\n 留在
    w:t 会被编辑器按单行测量，行盒溢出导致修订文字上下重叠。"""
    f = finding(original_text="30 days", recommended_text="14 days\n(加急)\t待复核")
    source = docx_bytes([TEXT])
    items = resolved_docx_items(TEXT, [f])
    result = delivery.build_docx_review_artifact(
        source, delivery.build_docx_operations(items), author="Reviewer"
    )
    with zipfile.ZipFile(io.BytesIO(result.review_docx_bytes)) as archive:
        xml = archive.read("word/document.xml").decode()
    from xml.etree import ElementTree as ET

    root = ET.fromstring(xml)
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for node in root.iter(f"{w}t"):
        assert "\n" not in (node.text or "")
        assert "\r" not in (node.text or "")
        assert "\t" not in (node.text or "")
    assert _revision_texts(xml, "ins") == ["14 days(加急)待复核"]
    (ins,) = tuple(root.iter(f"{w}ins"))
    assert sum(1 for _ in ins.iter(f"{w}br")) == 1
    assert sum(1 for _ in ins.iter(f"{w}tab")) == 1


@pytest.mark.parametrize(
    ("action", "recommended_text", "accepted", "deleted"),
    [
        ("replace", "14 days", TEXT.replace("30 days", "14 days"), ["30 days"]),
        ("delete", "", "Buyer shall pay within  after invoice.", ["30 days"]),
        (
            "insert",
            "approximately ",
            "Buyer shall pay within approximately 30 days after invoice.",
            [],
        ),
    ],
)
def test_minimal_findings_drive_real_docx_revisions(action, recommended_text, accepted, deleted):
    """可选展示字段缺省时，定位结果仍须驱动正确的真实 OOXML 修订。"""
    raw = finding(action=action, recommended_text=recommended_text)
    for optional in ("comment", "verification_note"):
        raw.pop(optional)
    if action == "delete":
        raw.pop("recommended_text")

    source = docx_bytes([TEXT])
    items = resolved_docx_items(TEXT, [raw])
    assert items[0]["status"] == "located"
    artifact = delivery.build_docx_deliverable(
        source, delivery.build_docx_operations(items), "Reviewer"
    )
    assert artifact is not None
    with zipfile.ZipFile(io.BytesIO(artifact)) as archive:
        xml = archive.read("word/document.xml")
    assert _accepted_text(xml)[0] == accepted
    assert _rejected_text(xml)[0] == TEXT
    assert sorted(_revision_texts(xml, "del")) == deleted


def test_comment_only_minimal_finding_stays_out_of_edit_operations():
    raw = finding(
        action="comment",
        comment="建议明确付款节点",
        original_text="",
        recommended_text="",
    )
    raw.pop("verification_note")
    items = resolved_docx_items(TEXT, [raw])
    assert items[0]["status"] == "located"
    assert delivery.build_docx_operations(items) == []
    assert delivery._suggestion_text(raw) == "建议明确付款节点"


def test_real_docx_accept_and_reject_preserve_unmodified_text():
    text = "Buyer pays 30 days after invoice; governing law is Singapore."
    f = finding(anchor={"quote": "30 days"}, original_text="30 days", recommended_text="14 days")
    source = docx_bytes([text])
    items = resolved_docx_items(text, [f])
    artifact = delivery.build_docx_deliverable(
        source, delivery.build_docx_operations(items), "Reviewer"
    )
    assert artifact is not None
    with zipfile.ZipFile(io.BytesIO(artifact)) as archive:
        xml = archive.read("word/document.xml")
    assert _accepted_text(xml)[0] == text.replace("30 days", "14 days")
    assert _rejected_text(xml)[0] == text


def test_real_table_paragraph_text_excludes_display_location():
    document = Document()
    document.add_table(rows=1, cols=1).cell(0, 0).text = "Pay 30 days."
    buffer = io.BytesIO()
    document.save(buffer)
    data = buffer.getvalue()

    paragraphs = delivery._read_paragraphs(data).paragraphs
    assert paragraphs == [{"id": "0", "text": "Pay 30 days."}]
    items = delivery._resolve_docx_items(data, [finding(anchor={"quote": "30 days"})])
    assert items[0]["status"] == "located"
    assert items[0]["edit_span"] == (4, 11)
    artifact = delivery.build_docx_deliverable(
        data, delivery.build_docx_operations(items), "Reviewer"
    )
    assert artifact is not None


def test_real_table_numeric_alias_and_insert_summary():
    document = Document()
    cell = document.add_table(rows=1, cols=1).cell(0, 0)
    cell.text = "Pay alpha"
    cell.add_paragraph("Beta gamma")
    paragraphs = cell.paragraphs
    namespace = "{http://schemas.microsoft.com/office/word/2010/wordml}"
    for paragraph, para_id in zip(paragraphs, ("1A2B3C4D", "2B3C4D5E"), strict=True):
        paragraph._p.set(f"{namespace}paraId", para_id)
    buffer = io.BytesIO()
    document.save(buffer)
    data = buffer.getvalue()

    first = finding(
        id="F1", anchor={"quote": "alpha"}, original_text="alpha", recommended_text="alpha revised"
    )
    second = finding(
        id="F2", anchor={"quote": "Beta"}, original_text="Beta", recommended_text="Beta revised"
    )
    items = delivery._resolve_docx_items(data, [first, second])
    assert [item["para_id"] for item in items] == ["1A2B3C4D", "1"]
    result = delivery.build_docx_review_artifact(
        data, delivery.build_docx_operations(items), author="Reviewer"
    )
    assert result.pending_changes >= 2

    insert = finding(
        action="insert",
        anchor={"quote": "alpha"},
        original_text="alpha",
        recommended_text="before ",
    )
    insert_items = delivery._resolve_docx_items(data, [insert])
    inserted = delivery.build_docx_review_artifact(
        data, delivery.build_docx_operations(insert_items), author="Reviewer"
    )
    assert inserted.insertions == len("before ") and inserted.deletions == 0


def test_real_heading_and_list_display_prefixes_are_not_source_text():
    document = Document()
    document.add_heading("Heading target", level=1)
    document.add_paragraph("List target", style="List Bullet")
    buffer = io.BytesIO()
    document.save(buffer)
    data = buffer.getvalue()

    assert [p["text"] for p in delivery._read_paragraphs(data).paragraphs] == [
        "Heading target",
        "List target",
    ]
    findings = [
        finding(
            id="F1",
            anchor={"quote": "Heading target"},
            original_text="Heading",
            recommended_text="Heading revised",
        ),
        finding(
            id="F2",
            anchor={"quote": "List target"},
            original_text="List",
            recommended_text="List revised",
        ),
    ]
    items = delivery._resolve_docx_items(data, findings)
    assert [item["status"] for item in items] == ["located", "located"]
    artifact = delivery.build_docx_deliverable(
        data, delivery.build_docx_operations(items), "Reviewer"
    )
    assert artifact is not None


def test_real_clause_number_locates_paragraph(tmp_path):
    """回归：clause 填真实条款号时不得把整条 finding 判为 not_found。"""
    f = finding(
        id="F-001",
        clause="第4.2条",
        anchor={"quote": CN_CLAUSE},
        original_text="30日",
        recommended_text="14日",
    )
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


def test_image_only_pdf_has_no_text_layer():
    item = delivery._resolve_pdf(
        image_only_pdf_bytes(), [finding(anchor={"quote": "scanned contract"})]
    )[0]

    assert item["status"] == "no_text_layer"
    assert item["hit_count"] == 0


@pytest.mark.parametrize(
    ("source_text", "quote"),
    [
        ("付款 30 日。", "付款30日"),
        ("ＡＢＣ１２３", "ABC123"),
        ("café contract", "café"),
        ("ﬁrm obligation", "firm obligation"),
    ],
)
def test_pdf_uses_normalized_full_text_mapping(source_text, quote):
    source = unicode_pdf_bytes(source_text)

    item = delivery._resolve_pdf(source, [finding(anchor={"quote": quote})])[0]

    assert item["status"] == "located", item
    assert item["hit_count"] == 1
    assert item["page"] == 0
    assert len(item["quad_points"]) >= 8


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_pdf_cross_line_quote_survives_rotation_and_line_order(rotation):
    quote = "within 30 days"
    source = pdf_bytes("Buyer shall pay within\n30 days after invoice.")
    source = with_rotation(source, rotation)
    item = resolve(
        source,
        [
            finding(
                anchor={"quote": quote},
                original_text=quote,
                recommended_text="within 14 days",
            )
        ],
        "pdf",
    )[0]

    assert item["status"] == "located", item
    assert item["hit_count"] == 1
    assert len(item["quad_points"]) == 16


def two_column_pdf_bytes() -> bytes:
    from reportlab.pdfgen import canvas

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=(612, 792))
    pdf.setFont("Helvetica", 11)
    pdf.drawString(72, 700, "Left alpha one")
    pdf.drawString(72, 680, "Left gamma two")
    pdf.drawString(330, 700, "Right beta one")
    pdf.drawString(330, 680, "Right delta two")
    pdf.save()
    return output.getvalue()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_multiline_columns_are_matched_independently_even_when_lines_reverse(rotation):
    source = with_rotation(two_column_pdf_bytes(), rotation)
    left = resolve(source, [finding(anchor={"quote": "Left alpha one"})], "pdf")[0]
    right = resolve(source, [finding(anchor={"quote": "Right beta one"})], "pdf")[0]
    assert left["status"] == "located" and left["hit_count"] == 1, left
    assert right["status"] == "located" and right["hit_count"] == 1, right
    # Adjacent lines from the same reading sequence remain matchable.
    left_cross_line = resolve(
        source,
        [
            finding(
                anchor={"quote": "Left alpha one Left gamma two"},
            )
        ],
        "pdf",
    )[0]
    assert left_cross_line["status"] == "located", left_cross_line
    assert len(left_cross_line["quad_points"]) == 16

    crossing_quotes = [
        "Left alpha one Right beta one",
        "Right beta one Left gamma two",
        "Left gamma two Right delta two",
        "Right delta two Left alpha one",
    ]
    for quote in crossing_quotes:
        item = resolve(source, [finding(anchor={"quote": quote})], "pdf")[0]
        assert item["status"] == "not_found", (quote, item)
        assert item["quad_points"] == []


def overlapping_long_line_columns_pdf_bytes(*, narrow: bool = False) -> bytes:
    """Independent Review R1 counterexamples for horizontal-overlap grouping."""
    from reportlab.pdfgen import canvas

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=(612, 792))
    pdf.setFont("Helvetica", 11)
    if narrow:
        pdf.drawString(72, 700, "Left alpha one")
        pdf.drawString(150, 700, "Right beta one")
        pdf.drawString(72, 680, "Left gamma two")
        pdf.drawString(150, 680, "Right delta two")
    else:
        pdf.drawString(72, 720, "Left alpha long line reaches beyond x330 and keeps going")
        pdf.drawString(72, 680, "Left gamma long line reaches beyond x330 and keeps going")
        pdf.drawString(330, 700, "Right beta one")
        pdf.drawString(330, 660, "Right delta two")
    pdf.save()
    return output.getvalue()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("narrow", [False, True], ids=["long-overlap", "narrow-gap"])
def test_r1_column_counterexamples_cannot_write_cross_column_highlights(narrow, rotation):
    source = with_rotation(overlapping_long_line_columns_pdf_bytes(narrow=narrow), rotation)
    quote = (
        "Left alpha one Right beta one"
        if narrow
        else "Left alpha long line reaches beyond x330 and keeps going Right beta one"
    )
    item = resolve(source, [finding(anchor={"quote": quote})], "pdf")[0]

    assert item["status"] in {"not_found", "geometry_unavailable"}, item
    assert item["quad_points"] == []


def same_line_columns_pdf_bytes() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 11 Tf 72 700 Td (Left alpha one) Tj 1 0 0 1 330 700 Tm (Right beta one) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def test_same_text_line_columns_cannot_join_in_one_quote():
    source = same_line_columns_pdf_bytes()
    left = resolve(source, [finding(anchor={"quote": "Left alpha one"})], "pdf")[0]
    right = resolve(source, [finding(anchor={"quote": "Right beta one"})], "pdf")[0]
    assert left["status"] == "located"
    assert right["status"] == "located"
    crossing = resolve(
        source,
        [
            finding(
                anchor={"quote": "Left alpha one Right beta one"},
            )
        ],
        "pdf",
    )[0]
    assert crossing["status"] == "geometry_unavailable", crossing
    assert crossing["quad_points"] == []


@pytest.mark.parametrize(
    ("first_x", "second_x"),
    [(100, 72), (72, 96)],
    ids=["first-indent", "hanging"],
)
def test_indented_cross_line_quote_fails_closed_instead_of_guessing_column_path(
    first_x,
    second_x,
):
    from reportlab.pdfgen import canvas

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=(612, 792))
    pdf.setFont("Helvetica", 11)
    pdf.drawString(first_x, 720, "Buyer shall pay within")
    pdf.drawString(second_x, 700, "30 days after invoice.")
    pdf.save()

    item = resolve(
        output.getvalue(),
        [
            finding(
                anchor={"quote": "within 30 days"},
            )
        ],
        "pdf",
    )[0]

    assert item["status"] == "geometry_unavailable", item
    assert item["search_status"] == "candidate_found"
    assert item["quad_points"] == []


def test_first_line_indent_in_single_column_body_is_allowed():
    from reportlab.pdfgen import canvas

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=(612, 792))
    pdf.setFont("Helvetica", 11)
    pdf.drawString(72, 750, "Body clause before the quoted paragraph is long enough.")
    pdf.drawString(72, 730, "Another body line establishes the ordinary left edge.")
    pdf.drawString(100, 700, "Buyer shall pay within")
    pdf.drawString(72, 680, "30 days after invoice. This line is also long enough.")
    pdf.drawString(72, 660, "Final body line closes the paragraph and remains aligned.")
    pdf.save()

    item = resolve(
        output.getvalue(),
        [
            finding(
                anchor={"quote": "within 30 days"},
            )
        ],
        "pdf",
    )[0]

    assert item["status"] == "located", item
    assert item["quad_points"]


def test_guide_line_followed_by_indented_options_is_a_valid_reading_path():
    from reportlab.pdfgen import canvas

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=(612, 792))
    pdf.setFont("Helvetica", 11)
    pdf.drawString(72, 750, "Body clause before the guide is long enough to establish context.")
    pdf.drawString(72, 730, "Another body line establishes the ordinary left edge here.")
    pdf.drawString(72, 700, "Any party may bring the dispute before:")
    pdf.drawString(112, 670, "Option one court at the contract signing place.")
    pdf.drawString(112, 640, "Option two court at the project location.")
    pdf.drawString(112, 610, "Option three court at the party location.")
    pdf.save()

    item = resolve(
        output.getvalue(),
        [
            finding(
                anchor={"quote": "before: Option one court at the contract signing place."},
            )
        ],
        "pdf",
    )[0]

    assert item["status"] == "located", item
    assert len(item["quad_points"]) == 16


def test_font_change_within_same_text_object_chain_keeps_phrase_matchable():
    from reportlab.pdfgen import canvas

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=(612, 792))
    text = pdf.beginText(72, 700)
    text.setFont("Helvetica-Bold", 11)
    text.textOut("Buyer ")
    text.setFont("Helvetica", 11)
    text.textOut("shall pay")
    pdf.drawText(text)
    pdf.save()

    item = resolve(output.getvalue(), [finding(anchor={"quote": "Buyer shall"})], "pdf")[0]

    assert item["status"] == "located", item
    assert item["hit_count"] == 1
    assert item["quad_points"]


def test_tj_array_font_continuation_handles_space_at_object_boundary():
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 11 Tf 1 0 0 1 72 700 Tm [(Buyer) 0 ( shall)] TJ /F1 11 Tf [( pay)] TJ ET"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)

    item = resolve(
        output.getvalue(),
        [
            finding(
                anchor={"quote": "Buyer shall pay"},
            )
        ],
        "pdf",
    )[0]

    assert item["status"] == "located", item
    assert item["hit_count"] == 1
    assert item["quad_points"]


def fill_line_pdf_bytes(*, with_line: bool | str) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        }
    )
    line = b"q 1 0 0 1 140 698 cm 0 0 m 195 0 l S Q" if with_line else b""
    if with_line == "page-wide":
        line = b"q 1 0 0 1 72 698 cm 0 0 m 470 0 l S Q"
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 11 Tf 72 700 Td (Buyer shall fill:) Tj "
        b"1 0 0 1 330 700 Tm (or accept) Tj ET " + line
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def test_horizontal_fill_line_allows_large_intraline_gap_only_when_line_covers_it():
    f = finding(anchor={"quote": "fill: or accept"})
    filled = resolve(fill_line_pdf_bytes(with_line=True), [f], "pdf")[0]
    without_line = resolve(fill_line_pdf_bytes(with_line=False), [f], "pdf")[0]
    page_wide = resolve(fill_line_pdf_bytes(with_line="page-wide"), [f], "pdf")[0]

    assert filled["status"] == "located", filled
    assert without_line["status"] == "geometry_unavailable", without_line
    assert without_line["quad_points"] == []
    assert page_wide["status"] == "geometry_unavailable", page_wide
    assert page_wide["quad_points"] == []


def test_same_bt_tm_column_jump_is_not_a_font_continuation():
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    fonts = {}
    for name, base_font in (("F1", "Helvetica"), ("F2", "Helvetica-Bold")):
        fonts[NameObject(f"/{name}")] = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject(f"/{base_font}"),
            }
        )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(fonts),
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 11 Tf 1 0 0 1 72 700 Tm (Left alpha one) Tj "
        b"/F2 11 Tf 1 0 0 1 150 700 Tm (Right beta one) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)

    item = resolve(
        output.getvalue(),
        [
            finding(
                anchor={"quote": "Left alpha one Right beta one"},
            )
        ],
        "pdf",
    )[0]

    assert item["status"] == "geometry_unavailable", item
    assert item["quad_points"] == []


def test_same_bt_tj_numeric_shift_column_jump_is_not_a_font_continuation():
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    fonts = {}
    for name, base_font in (("F1", "Helvetica"), ("F2", "Helvetica-Bold")):
        fonts[NameObject(f"/{name}")] = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject(f"/{base_font}"),
            }
        )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(fonts),
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 11 Tf 1 0 0 1 72 700 Tm (Left alpha one) Tj "
        b"/F2 11 Tf [-752.909 (Right beta one)] TJ ET"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)

    item = resolve(
        output.getvalue(),
        [
            finding(
                anchor={"quote": "Left alpha one Right beta one"},
            )
        ],
        "pdf",
    )[0]

    assert item["status"] == "geometry_unavailable", item
    assert item["quad_points"] == []


def test_pypdf_reader_failure_only_disables_optional_font_evidence(monkeypatch):
    import pypdf

    source = pdf_bytes("Buyer shall pay")

    def fail_reader(*_args, **_kwargs):
        raise pypdf.errors.PdfReadError("broken optional content stream")

    # _resolve_pdf imports pypdf locally, so patch the shared module attribute.
    monkeypatch.setattr(pypdf, "PdfReader", fail_reader)

    item = resolve(source, [finding(anchor={"quote": "Buyer"})], "pdf")[0]

    assert item["status"] == "located", item
    assert item["quad_points"]


def test_nonadjacent_lines_cannot_skip_an_intervening_line():
    from reportlab.pdfgen import canvas

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=(612, 792))
    pdf.setFont("Helvetica", 11)
    pdf.drawString(72, 700, "Alpha first line")
    pdf.drawString(140, 680, "Beta indented middle")
    pdf.drawString(72, 660, "Gamma last line")
    pdf.save()
    source = output.getvalue()
    skipped = resolve(
        source,
        [
            finding(
                anchor={"quote": "Alpha first line Gamma last line"},
            )
        ],
        "pdf",
    )[0]
    assert skipped["status"] == "not_found", skipped
    middle = resolve(source, [finding(anchor={"quote": "Beta indented middle"})], "pdf")[0]
    assert middle["status"] == "located", middle


def test_wide_header_does_not_join_columns():
    from reportlab.pdfgen import canvas

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=(612, 792))
    pdf.setFont("Helvetica", 11)
    pdf.drawString(72, 730, "WIDE HEADER EXTENDS PAST RIGHT COLUMN START")
    pdf.drawString(72, 700, "Left alpha one")
    pdf.drawString(72, 680, "Left gamma two")
    pdf.drawString(330, 700, "Right beta one")
    pdf.drawString(330, 680, "Right delta two")
    pdf.save()
    source = output.getvalue()
    for quote in ("Left alpha one Right beta one", "Right beta one Left gamma two"):
        item = resolve(source, [finding(anchor={"quote": quote})], "pdf")[0]
        assert item["status"] == "not_found", item


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_line_start_degenerate_ligature_chars_are_not_dropped(rotation):
    source = unicode_pdf_bytes("ﬁrm obligation")
    source = with_rotation(source, rotation)
    item = resolve(source, [finding(anchor={"quote": "firm obligation"})], "pdf")[0]
    assert item["status"] == "located", item


def test_combining_accent_does_not_create_a_visual_split():
    class CombiningTextPage(_CharBoxes):
        def count_chars(self):
            return 3

        def get_text_range(self, index, count):
            return ["e", "\u0301", "c"][index]

    boxes = [(90, 700, 96, 707), (93, 706, 96, 710), (100, 700, 106, 707)]
    lines = delivery._visual_lines(CombiningTextPage(boxes), frozenset())
    assert lines == [[[0, 1, 2]]]


def test_page_number_and_short_header_do_not_disable_body_cross_line_quote():
    source = pdf_bytes("Buyer shall pay within\n30 days after invoice.")
    writer = PdfWriter()
    writer.clone_document_from_reader(PdfReader(io.BytesIO(source)))
    page = writer.pages[0]
    extra = DecodedStreamObject()
    extra.set_data(
        b"q BT /F1 11 Tf 540 40 Td (2) Tj ET Q q BT /F1 11 Tf 260 730 Td (SHORT TITLE) Tj ET Q"
    )
    original_stream = page.get_contents()
    assert original_stream is not None
    page[NameObject("/Contents")] = ArrayObject(
        [
            writer._add_object(original_stream),
            writer._add_object(extra),
        ]
    )
    output = io.BytesIO()
    writer.write(output)
    item = resolve(
        output.getvalue(),
        [
            finding(
                anchor={"quote": "within 30 days"},
            )
        ],
        "pdf",
    )[0]
    assert item["status"] == "located", item


def test_narrow_same_line_columns_cannot_join():
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 11 Tf 72 700 Td (Left alpha one) Tj "
        b"1 0 0 1 182 700 Tm (Right beta one) Tj "
        b"72 680 Td (Left gamma two) Tj "
        b"1 0 0 1 182 680 Tm (Right delta two) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    source = output.getvalue()
    for quote in ("Left alpha one Right beta one", "Right beta one Left gamma two"):
        item = resolve(source, [finding(anchor={"quote": quote})], "pdf")[0]
        assert item["status"] == "geometry_unavailable", (quote, item)
        assert item["quad_points"] == []


def test_pdf_first_page_geometry_does_not_use_last_page_text():
    source = pdf_bytes("TARGET", "x")

    item = delivery._resolve_pdf(source, [finding(anchor={"quote": "TARGET"})])[0]
    single = delivery._resolve_pdf(pdf_bytes("TARGET"), [finding(anchor={"quote": "TARGET"})])[0]

    assert item["status"] == "located"
    assert item["page"] == 0
    assert item["quad_points"][0::2] == single["quad_points"][0::2]


def test_text_resolution_builds_full_mapper_once(monkeypatch):
    full_text_calls = 0
    original = delivery.TextMap.build

    @classmethod
    def _build(cls, text):
        nonlocal full_text_calls
        if text == TEXT:
            full_text_calls += 1
        return original.__func__(cls, text)

    monkeypatch.setattr(delivery.TextMap, "build", _build)
    findings = [finding(anchor={"quote": "30 days"}) for _ in range(3)]

    delivery._resolve_text(TEXT.encode(), findings)

    assert full_text_calls == 1


def test_pdf_counts_normalized_hits_across_pages_including_overlaps():
    first = unicode_pdf_bytes("ＡＡＡ")
    second = unicode_pdf_bytes("AAA")
    writer = PdfWriter()
    for data in (first, second):
        writer.append(PdfReader(io.BytesIO(data)))
    output = io.BytesIO()
    writer.write(output)

    item = delivery._resolve_pdf(output.getvalue(), [finding(anchor={"quote": "AA"})])[0]

    assert item["status"] == "ambiguous"
    assert item["hit_count"] == 4


def test_pdf_native_search_survives_fragmented_reading_orders(monkeypatch):
    source = pdf_bytes(TEXT)
    monkeypatch.setattr(delivery, "_pdf_text_orders", lambda *_args: ())

    item = delivery._resolve_pdf(source, [finding()])[0]

    assert item["status"] == "located"
    assert item["search_stage"] == "native"
    assert item["hit_count"] == 1
    assert item["quad_points"]


def test_pdf_native_hit_without_geometry_is_not_not_found(monkeypatch):
    source = pdf_bytes(TEXT)
    monkeypatch.setattr(delivery, "_pdf_text_orders", lambda *_args: ())
    monkeypatch.setattr(delivery, "_quad_from_char_indices", lambda *_args: [])

    item = delivery._resolve_pdf(source, [finding()])[0]

    assert item["status"] == "geometry_unavailable"
    assert item["search_status"] == "candidate_found"
    assert item["anchor_status"] == "geometry_unavailable"
    assert item["search_stage"] == "native"


def test_pdf_content_stream_decoder_uses_original_bytes_with_tounicode():
    from types import SimpleNamespace

    from pypdf.generic import ByteStringObject, TextStringObject

    font = SimpleNamespace(character_map={"\x99": "阶", "\x14": "("})
    high_byte_text = TextStringObject(b"\x99")
    byte_text = ByteStringObject(b"\x14")

    assert str(high_byte_text) != "阶"
    assert delivery._display_operand_text([high_byte_text], font) == "阶"
    assert delivery._display_operand_text([byte_text], font) == "("
    assert (
        delivery._display_operand_text(
            [
                ArrayObject(
                    [
                        high_byte_text,
                        NumberObject(0),
                        byte_text,
                    ]
                )
            ],
            font,
        )
        == "阶("
    )


def test_underline_gap_coverage_ignores_duplicate_and_disjoint_segments():
    assert delivery._underlines_gap(((10.0, 80.0, 90.0),) * 3, 0.0, 100.0, 100.0, 10.0) is False
    assert (
        delivery._underlines_gap(
            ((0.0, 50.0, 90.0), (50.0, 100.0, 90.0)),
            0.0,
            100.0,
            100.0,
            10.0,
        )
        is True
    )


def test_pdf_normalized_search_maps_python_offsets_to_raw_indices():
    class MultiCodePointTextPage:
        chars = ("A", "e\u0301", "B")

        def count_chars(self):
            return len(self.chars)

        def get_text_range(self, index, count):
            assert count == 1
            return self.chars[index]

    matches = delivery._pdf_normalized_page_matches(
        MultiCodePointTextPage(), [delivery._normalize("é")]
    )[0]

    assert len(matches) == 1
    assert matches[0]["char_indices"] == (1,)


def test_pdf_direct_order_expands_multicodepoint_raw_character_map():
    class MultiCodePointTextPage:
        def get_text_range(self, index, count):
            return "e\u0301" if index == 7 else "B"

    order = delivery._direct_text_order(MultiCodePointTextPage(), [[7, 8]])

    assert order.text == "e\u0301B"
    assert order.chars == (7, 7, 8)


def test_pdf_normalized_page_search_returns_raw_indices():
    source = pdf_bytes(TEXT)
    import pypdfium2

    pdf = pypdfium2.PdfDocument(source)
    try:
        textpage = pdf[0].get_textpage()
        quote = delivery._normalize("within 30 days")
        matches = delivery._pdf_normalized_page_matches(textpage, [quote])[0]
        assert len(matches) == 1
        match = matches[0]
        raw_text = textpage.get_text_range(0, textpage.count_chars())
    finally:
        pdf.close()

    assert match["mapping_failed"] is False
    assert match["search_stage"] == "normalized_raw_page"
    assert "".join(raw_text[index] for index in match["char_indices"]) == "within 30 days"
    assert all(isinstance(index, int) for index in match["char_indices"])


def test_pdf_unmappable_char_span_does_not_guess_geometry(monkeypatch):
    source = unicode_pdf_bytes("ABC")
    monkeypatch.setattr(delivery, "_pdf_match_char_span", lambda *_args: None)

    item = delivery._resolve_pdf(source, [finding(anchor={"quote": "B"})])[0]

    assert item["status"] == "geometry_unavailable"
    assert item["hit_count"] == 1
    assert item["quad_points"] == []


def test_operations_cover_only_actual_edit_spans():
    second = finding(
        id="F2",
        action="delete",
        original_text="invoice",
        recommended_text="",
        anchor={"quote": "invoice"},
    )
    items = [located_item(), located_item(id="F2", finding=second)]
    operations = delivery.build_docx_operations(items)
    assert [(op["search"], op["replaceWith"]) for op in operations] == [
        ("invoice", ""),
        ("30 days", "14 days"),
    ]
    assert all(op["ref"] == "0" for op in operations)


def test_operation_rejects_item_without_resolved_edit_span():
    """operation 只消费 resolve 产物；缺失 edit_span 时不重新猜位置。"""
    items = [
        located_item(edit_span=None),
        located_item(
            id="F2", finding=finding(id="F2", original_text="invoice", recommended_text="receipt")
        ),
    ]
    operations = delivery.build_docx_operations(items)
    assert len(operations) == 1
    assert operations[0]["search"] == "invoice"
    assert items[0]["status"] == "invalid_original_text"
    assert items[1]["status"] == "located"


def test_operation_overlap_is_scoped_to_same_paragraph():
    first = finding(
        id="F1",
        anchor={"quote": "alpha pay 30 days"},
        original_text="30 days",
        recommended_text="14 days",
    )
    second = finding(
        id="F2",
        anchor={"quote": "beta pays 30 days"},
        original_text="30 days",
        recommended_text="60 days",
    )
    paragraphs = doc(
        [
            {"id": "0", "text": "alpha pay 30 days."},
            {"id": "1", "text": "beta pays 30 days."},
        ]
    )
    with patch.object(delivery, "_read_paragraphs", return_value=paragraphs):
        items = resolve(b"x", [first, second], "docx")
    operations = delivery.build_docx_operations(items)
    assert [item["status"] for item in items] == ["located", "located"]
    assert {op["ref"] for op in operations} == {"0", "1"}


@pytest.mark.parametrize(
    "quote,original,expected",
    [
        ("30 days after.", "30 days ", (4, 12)),
        (" 30 days after.", " 30 days", (4, 12)),
    ],
)
def test_quote_edge_whitespace_can_be_part_of_edit(quote, original, expected):
    text = "Pay 30 days after."
    if original.startswith(" "):
        text = "Pay  30 days after."
    f = finding(
        anchor={"quote": quote}, original_text=original, action="delete", recommended_text=""
    )
    item = resolved_docx_items(text, [f])[0]
    assert item["status"] == "located" and item["edit_span"] == expected


def test_operation_conflict_only_marks_overlapping_items_ambiguous():
    items = [
        located_item(),
        located_item(id="F2", finding=finding(id="F2", original_text="30", recommended_text="60")),
        located_item(
            id="F3", finding=finding(id="F3", original_text="invoice", recommended_text="receipt")
        ),
    ]
    operations = delivery.build_docx_operations(items)
    assert len(operations) == 1
    assert operations[0]["search"] == "invoice"
    assert [item["status"] for item in items] == ["ambiguous", "ambiguous", "located"]


def test_comment_only_group_marked_unsupported():
    """回归：docx 桥不生成 Word 批注，comment 类不得谎报已落痕。"""
    comment = finding(id="F2", action="comment", original_text="", recommended_text="")
    items = [located_item(id="F2", finding=comment)]
    operations = delivery.build_docx_operations(items)
    assert operations == []
    assert items[0]["status"] == "unsupported"
    assert delivery.build_docx_deliverable(b"x", operations, "author") is None


def test_no_executable_operations_never_calls_builder():
    with patch.object(delivery, "build_docx_review_artifact") as builder:
        assert delivery.build_docx_deliverable(b"x", [], "author") is None
    builder.assert_not_called()


def test_real_docx_deliverable_and_source_unchanged(tmp_path):
    source = docx_bytes([TEXT, "Other clause."])
    operations = delivery.build_docx_operations([located_item()])
    artifact = delivery.build_docx_deliverable(source, operations, "Reviewer")
    with zipfile.ZipFile(io.BytesIO(artifact)) as archive:
        xml = archive.read("word/document.xml")
        assert b"w:ins" in xml and b"w:del" in xml
        assert b"w:author" in xml and b"Reviewer" in xml
    assert Document(io.BytesIO(artifact)).paragraphs
    source_path = tmp_path / "source.docx"
    source_path.write_bytes(source)
    before = hashlib.sha256(source_path.read_bytes()).hexdigest()
    delivery.build_docx_deliverable(source_path.read_bytes(), operations, "Reviewer")
    assert hashlib.sha256(source_path.read_bytes()).hexdigest() == before


def test_pdf_annotation_identity_bijection():
    """输入 id 集合 == 产物可解析 id 集合；每张卡片自带配对弹窗，不多不少。"""
    source = pdf_bytes(TEXT + "\n" + TEXT_SECOND)
    # 故意倒序喂入：产物顺序必须由几何决定，不能沿用输入顺序。
    findings = [
        finding(
            id="F2",
            clause="9",
            anchor={"quote": TEXT_SECOND},
            original_text="Singapore",
            recommended_text="the PRC",
        ),
        finding(id="F1"),
    ]
    items = resolve(source, findings, "pdf")
    artifact = delivery.build_pdf_deliverable(
        source, items, author="Reviewer", presentation=PRESENTATION
    )
    assert artifact is not None
    named = pdf_annots(artifact)
    on_page = [
        str(annot["/NM"])
        for annot in annots_on_page(artifact)
        if annot.get("/Subtype") == "/Highlight"
    ]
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


def test_new_review_annotations_preserve_existing_annotations_and_page_tree():
    source = _pdf_probe.add_annotation(pdf_bytes(), nm="existing-contract-note")
    before_reader = PdfReader(io.BytesIO(source))
    before_mediabox = [list(page.mediabox) for page in before_reader.pages]
    before_resources = [page.get("/Resources") for page in before_reader.pages]
    before_contents = [page.get_contents().get_data() for page in before_reader.pages]

    item = resolve(source, [finding()], "pdf")[0]
    artifact = delivery.build_pdf_deliverable(
        source, [item], author="Reviewer", presentation=PRESENTATION
    )
    assert artifact is not None

    diff = _pdf_probe.diff_annotations(source, artifact)
    assert diff["existing_preserved"] is True, diff
    assert diff["removed_or_unmatched_existing"] == []
    assert len(diff["modified_existing"]) == 0
    assert {item["nm"] for item in diff["added"] if item["subtype"] == "/Highlight"} == {"F1"}

    after_reader = PdfReader(io.BytesIO(artifact))
    assert [list(page.mediabox) for page in after_reader.pages] == before_mediabox
    assert [page.get("/Resources") for page in after_reader.pages] == before_resources
    assert [page.get_contents().get_data() for page in after_reader.pages] == before_contents
    assert len(after_reader.pages) == len(before_reader.pages)


def test_rotated_nonzero_crop_delivery_keeps_boxes_and_popup_inside_crop():
    source = pdf_bytes("Buyer shall pay within\n30 days after invoice.")
    writer = PdfWriter()
    writer.clone_document_from_reader(PdfReader(io.BytesIO(source)))
    page = writer.pages[0]
    page.rotate(90)
    page.cropbox = RectangleObject((20, 30, 590, 792))
    output = io.BytesIO()
    writer.write(output)
    source = output.getvalue()

    quote = "30 days after invoice."
    item = resolve(
        source,
        [
            finding(
                anchor={"quote": quote},
                original_text=quote,
                recommended_text="14 days after invoice.",
            )
        ],
        "pdf",
    )[0]
    assert item["status"] == "located"
    artifact = delivery.build_pdf_deliverable(
        source, [item], author="Reviewer", presentation=PRESENTATION
    )
    assert artifact is not None
    reread = PdfReader(io.BytesIO(artifact))
    assert int(reread.pages[0].rotation) == 90
    assert tuple(float(v) for v in reread.pages[0].cropbox) == pytest.approx((20, 30, 590, 792))
    left, bottom, right, top = cropbox_of(artifact)
    for annot in annots_on_page(artifact):
        rect = [float(v) for v in annot["/Rect"]]
        assert left <= rect[0] <= rect[2] <= right
        assert bottom <= rect[1] <= rect[3] <= top


def test_pdf_highlights_are_printable_and_translucent():
    """所有卡片都要能打印（/F 含 4），高亮要半透明（/CA=0.4）。"""
    source = pdf_bytes()
    artifact = delivery.build_pdf_deliverable(
        source,
        resolve(source, [finding()], "pdf"),
        author="Reviewer",
        presentation=PRESENTATION,
    )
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
    item = resolve(
        source,
        [finding(anchor={"quote": quote}, original_text=quote, recommended_text="within 14 days")],
        "pdf",
    )[0]
    assert item["status"] == "located"
    assert len(item["quad_points"]) == 16, "跨行引用必须按行拆成两个 quad"
    artifact = delivery.build_pdf_deliverable(
        source, [item], author="Reviewer", presentation=PRESENTATION
    )
    annot = pdf_annots(artifact)["F1"]
    assert [float(value) for value in annot["/QuadPoints"]] == pytest.approx(item["quad_points"])
    rect = [float(value) for value in annot["/Rect"]]
    for x, y in zip(item["quad_points"][0::2], item["quad_points"][1::2], strict=True):
        assert rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3], "quad 点必须落在 /Rect 内"
    assert rect[3] - rect[1] > 20, "外接框必须覆盖两行，否则高亮只剩半截"


def test_pdf_pages_and_document_structure_preserved():
    """注释留在各自页；/Lang 不得丢失——丢了就说明走了逐页重建而非文档级克隆。"""
    source = with_lang(pdf_bytes(TEXT, TEXT_SECOND))
    findings = [
        finding(id="F1"),
        finding(
            id="F2",
            clause="9",
            anchor={"quote": TEXT_SECOND},
            original_text="Singapore",
            recommended_text="the PRC",
        ),
    ]
    artifact = delivery.build_pdf_deliverable(
        source,
        resolve(source, findings, "pdf"),
        author="Reviewer",
        presentation=PRESENTATION,
    )
    reread = PdfReader(io.BytesIO(artifact))
    assert str(reread.trailer["/Root"]["/Lang"]) == "zh-CN"
    assert len(reread.pages) == 2
    page_ids = [
        [
            str(annot["/NM"])
            for annot in annots_on_page(artifact, page)
            if annot.get("/Subtype") == "/Highlight"
        ]
        for page in range(2)
    ]
    assert page_ids == [["F1"], ["F2"]]


def test_pdf_skipped_summary_anchor_inside_cropbox():
    """未定位的意见由汇总便签披露，且便签框不越出 CropBox（否则打印时被裁掉）。"""
    source = pdf_bytes()
    items = resolve(
        source,
        [
            finding(id="F1"),
            finding(
                id="F2",
                anchor={"quote": "missing text"},
                original_text="missing",
                recommended_text="x",
            ),
        ],
        "pdf",
    )
    artifact = delivery.build_pdf_deliverable(
        source, items, author="Reviewer", presentation=PRESENTATION
    )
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


@pytest.mark.parametrize(
    "items",
    [
        [{"id": "F1", "status": "no_text_layer"}],
        [{"id": "F1", "status": "located", "quad_points": []}],
    ],
)
def test_pdf_deliverable_none_without_geometry(items):
    """没有可落痕几何时返回 None，不能交付一个空白批注版。"""
    assert (
        delivery.build_pdf_deliverable(
            pdf_bytes(), items, author="Reviewer", presentation=PRESENTATION
        )
        is None
    )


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
        presentation=PRESENTATION,
    )
    highlights = [
        str(annot.get("/NM"))
        for annot in annots_on_page(artifact)
        if annot.get("/Subtype") == "/Highlight"
    ]
    assert highlights == ["F2"], "空几何的条目不得画高亮"
    summary = next(annot for annot in annots_on_page(artifact) if annot.get("/Subtype") == "/Text")
    assert "F1" in _text_of(summary, "/Contents"), "空几何的条目必须进跳过清单"
    assert "已定位但无可用几何" in _text_of(summary, "/Contents"), "披露必须说清原因"


def test_pdf_original_text_is_not_an_edit_contract():
    """PDF 只高亮 anchor.quote；original_text 不参与定位，也不应导致跳过。"""
    source = pdf_bytes()
    items = resolve(source, [finding(original_text="thirty (30) days")], "pdf")
    assert [item["status"] for item in items] == ["located"]
    artifact = delivery.build_pdf_deliverable(
        source, items, author="Reviewer", presentation=PRESENTATION
    )
    highlights = [
        str(annot.get("/NM"))
        for annot in annots_on_page(artifact)
        if annot.get("/Subtype") == "/Highlight"
    ]
    assert highlights == ["F1"]
    assert not [annot for annot in annots_on_page(artifact) if annot.get("/Subtype") == "/Text"], (
        "落痕成功时不应出现跳过便签"
    )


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
    report = {
        "format": fmt,
        "total": 1,
        "applied_inline": 0,
        "applied_comment": 0,
        "skipped": 1,
        "source": {"sha256": "0" * 64},
        "artifact_kind": "none",
        "highlighted": 0,
        "revisions_applied": 0,
        "skipped_by_stage": {"search": 0, "target": 0, "render": 0},
        "items": [],
    }
    assert delivery._require_format(fmt).delivery_note in delivery.render_opinion(
        [finding()], report, presentation=PRESENTATION
    )


@pytest.mark.parametrize(
    "box,highlight",
    [
        ((0.0, 0.0, 612.0, 792.0), (72.0, 700.0, 300.0, 712.0)),  # 常规：放右
        ((0.0, 0.0, 612.0, 792.0), (560.0, 700.0, 596.0, 712.0)),  # 贴右边缘：翻左
        ((0.0, 0.0, 200.0, 300.0), (150.0, 200.0, 190.0, 212.0)),  # 窄页：宽度要收缩
        ((0.0, 0.0, 612.0, 90.0), (100.0, 40.0, 300.0, 60.0)),  # 矮页：高度要收缩
        ((0.0, 0.0, 612.0, 792.0), (72.0, 100.0, 300.0, 740.0)),  # 超高引用：高度要封顶
        # 被裁剪的不可见文字：高亮锚点落在 CropBox 之外，弹窗仍必须留在页内。
        ((0.0, 0.0, 612.0, 792.0), (606.0, 700.0, 640.0, 712.0)),
        # 整段落在右边界之外：此时「翻到高亮左侧」也救不回来（x1 = 620 - 4），
        # 只有横向夹取能把它拉回页内。
        ((0.0, 0.0, 612.0, 792.0), (620.0, 700.0, 660.0, 712.0)),
    ],
)
def test_popup_rect_stays_inside_page(box, highlight):
    """弹窗越界，阅读器就自己择位并拉一条长引线——正是本重构要消灭的形态。"""
    x0, y0, x1, y1 = delivery._popup_rect(highlight, box)
    assert box[0] <= x0 < x1 <= box[2], "弹窗横向越出页面"
    assert box[1] <= y0 < y1 <= box[3], "弹窗纵向越出页面"


class _CharBoxes:
    """只实现 get_charbox 的最小桩：分行分段是纯几何问题，不需要真 PDF。"""

    def __init__(self, boxes):
        self._boxes = boxes

    def get_charbox(self, index):
        return self._boxes[index]


def _line(top, count, start=72.0, step=6.0, height=11.0, drift=0.0):
    return [
        (
            start + index * step,
            top - index * drift,
            start + (index + 1) * step,
            top + height - index * drift,
        )
        for index in range(count)
    ]


def test_quad_from_char_indices_groups_by_adjacency():
    """分段必须看相邻字符：基线倾斜与同基线大空隙都不能误拆误并。"""
    tilted = _line(700.0, 40, drift=0.27)
    assert len(delivery._quad_from_char_indices(_CharBoxes(tilted), range(40))) == 8
    two_blocks = _line(700.0, 10) + _line(700.0, 10, start=400.0)
    assert len(delivery._quad_from_char_indices(_CharBoxes(two_blocks), range(20))) == 16
    two_lines = _line(700.0, 10) + _line(678.0, 10)
    assert len(delivery._quad_from_char_indices(_CharBoxes(two_lines), range(20))) == 16


@pytest.mark.parametrize("text", [TEXT, "Buy", "Bu", "B", "W"])
@pytest.mark.parametrize("angle", [0.0, 0.12, -0.12])
def test_pdf_quad_follows_character_baseline_for_long_and_short_quotes(text, angle):
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_raw

    source = tilted_pdf_bytes(angle, text)
    current_finding = finding(anchor={"quote": text}, original_text=text, recommended_text=text)
    item = resolve(source, [current_finding], "pdf")[0]
    assert item["status"] == "located", item
    actual = item["quad_points"]
    assert len(actual) == 8

    document = pdfium.PdfDocument(source)
    textpage = document[0].get_textpage()
    raw = textpage.raw
    visible_indices = [
        index
        for index in range(textpage.count_chars())
        if textpage.get_charbox(index)[2] > textpage.get_charbox(index)[0]
    ]
    origins = {}
    for index in visible_indices:
        x, y = ctypes.c_double(), ctypes.c_double()
        assert pdfium_raw.FPDFText_GetCharOrigin(raw, index, ctypes.byref(x), ctypes.byref(y))
        origins[index] = (x.value, y.value)
    first_origin = origins[visible_indices[0]]
    last_origin = origins[visible_indices[-1]]
    if len(visible_indices) > 1:
        baseline_angle = math.atan2(
            last_origin[1] - first_origin[1],
            last_origin[0] - first_origin[0],
        )
    else:
        # The source fixture applies this exact text matrix. Do not derive the
        # expected angle from FPDFText_GetCharAngle, whose sign differs here.
        baseline_angle = angle
    cosine, sine = math.cos(baseline_angle), math.sin(baseline_angle)

    # Independent oracle: project every real character box onto the origin-derived
    # baseline, rather than comparing the implementation with its own resolver.
    projections = []
    for index in visible_indices:
        box = textpage.get_charbox(index)
        for x, y in ((box[0], box[1]), (box[2], box[1]), (box[0], box[3]), (box[2], box[3])):
            dx, dy = x - first_origin[0], y - first_origin[1]
            projections.append((cosine * dx + sine * dy, -sine * dx + cosine * dy))
    u0, u1 = min(u for u, _ in projections), max(u for u, _ in projections)
    v0, v1 = min(v for _, v in projections), max(v for _, v in projections)
    expected_uv = [(u0, v1), (u1, v1), (u0, v0), (u1, v0)]
    expected_points = [
        (first_origin[0] + cosine * u - sine * v, first_origin[1] + sine * u + cosine * v)
        for u, v in expected_uv
    ]
    actual_points = list(zip(actual[0::2], actual[1::2], strict=True))
    for actual_point, expected_point in zip(actual_points, expected_points, strict=True):
        assert math.dist(actual_point, expected_point) < 2.0, (
            text,
            angle,
            actual_points,
            expected_points,
        )

    if text == TEXT:
        edge = math.dist(actual_points[0], actual_points[1])
        assert 220 < edge < 245, (
            "the long quad edge must follow the text, not its axis-aligned width"
        )
    if angle == 0.0:
        xs, ys = actual[0::2], actual[1::2]
        boxes = [textpage.get_charbox(index) for index in visible_indices]
        assert min(xs) == pytest.approx(min(box[0] for box in boxes), abs=0.02)
        assert max(xs) == pytest.approx(max(box[2] for box in boxes), abs=0.02)
        assert min(ys) == pytest.approx(min(box[1] for box in boxes), abs=0.02)
        assert max(ys) == pytest.approx(max(box[3] for box in boxes), abs=0.02)


@pytest.mark.parametrize(
    "rotation,quadrant",
    [
        (0, (1, 1)),
        (90, (-1, 1)),
        (180, (-1, -1)),
        (270, (1, -1)),
    ],
)
def test_corner_icon_follows_page_rotation(rotation, quadrant):
    """页旋转后视觉右上角变了；算错角会把汇总便签放到页外，跳过披露就没人看见。"""
    source = with_rotation(pdf_bytes(), rotation)
    artifact = delivery.build_pdf_deliverable(
        source,
        [located_item(), {"id": "F2", "status": "not_found"}],
        author="Reviewer",
        presentation=PRESENTATION,
    )
    summary = next(annot for annot in annots_on_page(artifact) if annot.get("/Subtype") == "/Text")
    x0, y0, x1, y1 = (float(value) for value in summary["/Rect"])
    left, bottom, right, top = cropbox_of(artifact)
    assert left <= x0 < x1 <= right and bottom <= y0 < y1 <= top, "汇总便签不得越出页面"
    middle = ((x0 + x1) / 2, (y0 + y1) / 2)
    actual = (
        1 if middle[0] > (left + right) / 2 else -1,
        1 if middle[1] > (bottom + top) / 2 else -1,
    )
    assert actual == quadrant, f"rotation={rotation} 的汇总便签应落在视觉右上角"


@pytest.mark.parametrize(
    "action,extra,expected",
    [
        ("delete", {"recommended_text": ""}, "删除指定原文"),
        (
            "insert",
            {"original_text": "30 days", "recommended_text": "14 days"},
            "在指定原文前增加「14 days」",
        ),
        ("replace", {}, "14 days"),
        ("comment", {"original_text": "", "recommended_text": ""}, "建议缩短"),
    ],
)
def test_suggestion_text_never_empty(action, extra, expected):
    """意见书与卡片共用这份文案；delete 的 recommended_text 被契约强制为空。"""
    assert delivery._suggestion_text(finding(action=action, **extra)) == expected


def test_deliver_archives_source_sha_and_item_locations(tmp_path):
    item = finding(anchor={"quote": "30 days"})
    req = make_request(tmp_path, "contract.docx", docx_bytes([TEXT]), [item])
    req = replace(
        req,
        source_ref="att_1",
        source_path="sessions/s1/inbox/contract.docx",
        presentation=req.presentation,
        report_suffix=req.report_suffix,
    )
    report = delivery.deliver(req)
    source_sha = hashlib.sha256(req.source.read_bytes()).hexdigest()
    assert report["schema_version"] == "document-review-v1"
    assert report["source"] == {
        "ref": "att_1",
        "path": "sessions/s1/inbox/contract.docx",
        "name": "contract.docx",
        "sha256": source_sha,
    }
    assert report["items"][0]["hit_count"] == 1
    assert not Path(report["source"]["path"]).is_absolute()
    assert report["items"][0]["quote_span"] == [23, 30]
    assert report["items"][0]["edit_span"] == [23, 30]
    archived = json.loads(req.report.parent.joinpath("findings.json").read_text())
    assert archived["schema_version"] == "document-review-v1"
    assert archived["source"]["sha256"] == source_sha
    assert archived["findings"][0]["original_text"] == "30 days"


def test_bridge_failure_is_isolated_per_finding(tmp_path):
    text = "Alpha first and Beta second."
    first = finding(
        id="F1", anchor={"quote": "Alpha"}, original_text="Alpha", recommended_text="Alpha revised"
    )
    second = finding(
        id="F2", anchor={"quote": "Beta"}, original_text="Beta", recommended_text="Beta revised"
    )
    req = make_request(tmp_path, "contract.docx", docx_bytes([text]), [first, second])
    real_builder = delivery.build_docx_review_artifact

    def fail_second(base_bytes, operations, author, **kwargs):
        kwargs.pop("collect_failures", None)
        result = real_builder(base_bytes, operations, author=author, **kwargs)
        from prismclaw.engine.toolkit.office.docx_review_native import (
            BuildDocxReviewArtifactResult,
        )

        return BuildDocxReviewArtifactResult(
            review_docx_bytes=result.review_docx_bytes,
            review_docx_sha=result.review_docx_sha,
            pending_changes=result.pending_changes,
            insertions=result.insertions,
            deletions=result.deletions,
            note=result.note,
            operation_failures=({"findingId": "F2", "ref": "0", "error": "boom"},),
            applied_finding_ids=result.applied_finding_ids,
        )

    with patch.object(delivery, "build_docx_review_artifact", side_effect=fail_second):
        report = delivery.deliver(req)
    assert [item["status"] for item in report["items"]] == ["located", "bridge_failed"]
    assert report["items"][1]["error"] == "boom"
    assert report["applied_inline"] == 1 and report["skipped"] == 1
    assert report["artifact_kind"] == "revision"
    assert output(req, "contract_审阅修订版.docx").read_bytes().startswith(b"PK")


def test_total_bridge_failure_still_writes_opinion_and_report(tmp_path):
    from prismclaw.schema.agent.review_errors import DocxReviewEngineGapError

    req = make_request(tmp_path, "contract.docx", docx_bytes([TEXT]), [finding()])
    with patch.object(
        delivery,
        "build_docx_review_artifact",
        side_effect=DocxReviewEngineGapError("down"),
    ):
        report = delivery.deliver(req)
    assert report["items"][0]["status"] == "bridge_failed"
    assert report["artifact_kind"] == "none"
    assert report["applied_inline"] == 0 and report["skipped"] == 1
    assert not output(req, "contract_审阅修订版.docx").exists()
    opinion = output(req, "contract_审查意见书.md").read_text()
    assert "未生成落痕产物" in opinion and "down" in opinion
    assert report_path(req).is_file()


def test_programming_error_is_not_converted_to_bridge_failure(tmp_path):
    req = make_request(tmp_path, "contract.docx", docx_bytes([TEXT]), [finding()])
    with (
        patch.object(delivery, "build_docx_review_artifact", side_effect=KeyError("bug")),
        pytest.raises(KeyError),
    ):
        delivery.deliver(req)


def test_existing_tracked_changes_do_not_count_as_current_success(tmp_path):
    from prismclaw.engine.toolkit.office.docx_review_native import (
        BuildDocxReviewArtifactResult,
    )

    source = docx_bytes([TEXT])
    # 用合法旧修订构造输入：先在同一段替换 invoice，再以其产物作为新原件。
    first = finding(
        anchor={"quote": "30 days"}, original_text="30 days", recommended_text="14 days"
    )
    old_ops = [
        {
            "op": "suggest_change",
            "ref": "0",
            "search": "invoice",
            "replaceWith": "receipt",
            "findingId": "old",
        }
    ]
    changed = delivery.build_docx_review_artifact(source, old_ops, author="Old")
    assert changed.pending_changes > 0
    req = make_request(tmp_path, "contract.docx", changed.review_docx_bytes, [first])
    failure = {"findingId": "F1", "ref": "0", "error": "no current change"}
    result = BuildDocxReviewArtifactResult(
        review_docx_bytes=changed.review_docx_bytes,
        review_docx_sha=changed.review_docx_sha,
        pending_changes=changed.pending_changes,
        insertions=0,
        deletions=0,
        note="",
        operation_failures=(failure,),
        applied_finding_ids=(),
    )
    with patch.object(delivery, "build_docx_review_artifact", return_value=result):
        report = delivery.deliver(req)
    assert report["items"][0]["status"] == "bridge_failed"
    assert report["artifact_kind"] == "none"
    assert not output(req, "contract_审阅修订版.docx").exists()


def test_pdf_and_text_report_hit_counts():
    source = pdf_bytes(TEXT + "\n" + TEXT)
    items = resolve(source, [finding()], "pdf")
    assert items[0]["hit_count"] == 2 and items[0]["status"] == "ambiguous"
    text_items = resolve(TEXT.encode(), [finding()], "txt")
    assert text_items[0]["hit_count"] == 1


def test_run_report_counts_and_opinion(tmp_path):
    comment = finding(id="F2", action="comment", clause="9", original_text="", recommended_text="")
    findings = [finding(clause="0"), comment]
    req = make_request(tmp_path, "contract.docx", docx_bytes([TEXT]), findings)
    before = hashlib.sha256((tmp_path / "contract.docx").read_bytes()).hexdigest()
    report = delivery.deliver(req)
    assert (
        report["total"]
        == (report["applied_inline"] + report["applied_comment"] + report["skipped"])
        == 2
    )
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
    req = make_request(
        tmp_path,
        "contract.pdf",
        pdf_bytes(),
        [finding(anchor={"quote": "no such text"}, original_text="such", recommended_text="other")],
    )
    report = delivery.deliver(req)
    assert report["skipped"] == 1
    assert report["artifact_kind"] == "none", "没有产物就不能声称落了高亮"
    assert report["highlighted"] == 0 and report["render_succeeded"] is False
    assert "支持高亮与批注" in report["delivery_notice"]
    assert "本次没有生成批注版" in report["delivery_notice"]
    assert "不表示 PDF 不能添加备注" in report["delivery_notice"]
    assert not output(req, "contract_审阅批注版.pdf").exists()
    opinion = output(req, "contract_审查意见书.md").read_text()
    assert "不表示 PDF 不能添加备注" in opinion
    assert output(req, "contract_审查意见书.md").is_file()


def test_pdf_native_geometry_failure_is_counted_as_target_not_search(tmp_path):
    req = make_request(tmp_path, "contract.pdf", pdf_bytes(), [finding()])
    with (
        patch.object(delivery, "_pdf_text_orders", lambda *_args: ()),
        patch.object(delivery, "_native_geometry_is_continuous", return_value=False),
    ):
        report = delivery.deliver(req)

    assert report["items"][0]["status"] == "geometry_unavailable"
    assert report["items"][0]["search_status"] == "candidate_found"
    assert report["resolved_count"] == 0
    assert report["render_attempted"] is False
    assert report["skipped_by_stage"] == {"search": 0, "target": 1, "render": 0}
    assert report["items"][0]["delivery_status"] == "skipped"


def test_pdf_builder_none_does_not_count_resolved_item_as_applied(tmp_path):
    req = make_request(tmp_path, "contract.pdf", pdf_bytes(), [finding()])
    handler = replace(delivery._FORMATS["pdf"], build=lambda *_args, **_kwargs: None)
    with patch.dict(delivery._FORMATS, {"pdf": handler}):
        report = delivery.deliver(req)

    assert report["items"][0]["status"] == "bridge_failed"
    assert report["items"][0]["delivery_status"] == "skipped"
    assert report["applied_inline"] == 0 and report["skipped"] == 1
    assert report["resolved_count"] == 1
    assert report["render_attempted"] is True
    assert report["render_succeeded"] is False
    assert report["skipped_by_stage"]["render"] == 1
    assert report["artifact_kind"] == "none"
    assert "写入失败" in report["delivery_notice"]


def test_pdf_readback_missing_highlight_is_not_reported_as_applied(tmp_path):
    req = make_request(tmp_path, "contract.pdf", pdf_bytes(), [finding()])
    with patch.object(delivery, "_pdf_confirmed_annotation_ids", return_value=set()):
        report = delivery.deliver(req)

    assert report["items"][0]["status"] == "bridge_failed"
    assert report["items"][0]["delivery_status"] == "skipped"
    assert report["highlighted"] == 0 and report["applied_inline"] == 0
    assert report["skipped_by_stage"]["render"] == 1
    assert "回读未发现对应高亮" in report["items"][0]["error"]


def test_pdf_unreadable_readback_fails_closed_without_artifact(tmp_path):
    req = make_request(tmp_path, "contract.pdf", pdf_bytes(), [finding()])
    with patch.object(delivery, "_pdf_confirmed_annotation_ids", return_value=None):
        report = delivery.deliver(req)

    assert report["artifact_kind"] == "none"
    assert report["render_succeeded"] is False
    assert report["items"][0]["status"] == "bridge_failed"
    assert report["items"][0]["delivery_status"] == "skipped"
    assert not output(req, "contract_审阅批注版.pdf").exists()
    assert "无法回读校验" in report["items"][0]["error"]


def test_pdf_user_summary_counts_annotation_content_not_comment_actions(tmp_path):
    req = make_request(tmp_path, "contract.pdf", pdf_bytes(), [finding()])
    report = delivery.deliver(req)

    assert report["highlighted"] == 1
    assert "annotation_comments" not in report
    summary = delivery.delivery_count_summary(report)
    opinion = delivery.render_opinion([finding()], report, presentation=PRESENTATION)
    assert "已写入高亮/批注 1 项" in summary
    assert "批注 0 项" not in opinion


def test_docx_stage_counts_distinguish_search_target_and_comment(tmp_path):
    missing = finding(id="F2", anchor={"quote": "missing"})
    comment = finding(id="F3", action="comment", original_text="", recommended_text="")
    req = make_request(tmp_path, "contract.docx", docx_bytes([TEXT]), [finding(), missing, comment])

    report = delivery.deliver(req)

    assert report["resolved_count"] == 1
    assert report["skipped_by_stage"] == {"search": 1, "target": 0, "render": 0}
    by_id = {item["id"]: item for item in report["items"]}
    assert by_id["F2"]["search_status"] == "not_found"
    assert by_id["F3"]["search_status"] == "candidate_found"
    assert by_id["F3"]["target_status"] == "unsupported"


def test_delivery_notice_reads_current_report_stage_fields():
    report = {
        "format": "pdf",
        "total": 1,
        "skipped": 1,
        "artifact_kind": "none",
        "highlighted": 0,
        "applied_inline": 0,
        "applied_comment": 0,
        "skipped_by_stage": {"search": 1, "target": 0, "render": 0},
        "items": [],
    }
    notice = delivery.delivery_notice(report)
    assert "本次没有生成批注版" in notice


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
    second = make_request(
        tmp_path,
        "合同.md",
        TEXT.encode(),
        [finding(id="F2", issue="第二次审查意见")],
        audit_id="audit_b",
    )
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
        f"docx 桥依赖不可导入；请在 {bridge_dir} 下执行 npm ci。 stderr: {result.stderr.strip()}"
    )


def test_parse_read_document_lines_merges_continuation_lines():
    """回归：段落文本内嵌换行会让条目跨物理行，续行必须并回原条目，
    否则引文落在换行之后会被静默丢弃、误报 not_found。"""
    from prismclaw.engine.toolkit.office.docx_review_native import parse_read_document_lines

    text = "[0] line1\nline2 hidden tail\n[1] second paragraph"
    assert parse_read_document_lines(text) == [
        ("0", "line1\nline2 hidden tail"),
        ("1", "second paragraph"),
    ]


def test_real_docx_multiline_paragraph_read_keeps_full_text():
    """回归：w:t 内嵌字面换行的段落，读取后全文可检索，换行后续行不再丢失。"""
    from docx.oxml.ns import qn

    document = Document()
    run = document.add_paragraph().add_run("line1")
    run._r.find(qn("w:t")).text = "line1\nline2 hidden tail"
    buffer = io.BytesIO()
    document.save(buffer)
    data = buffer.getvalue()

    assert [p["text"] for p in delivery._read_paragraphs(data).paragraphs] == [
        "line1\nline2 hidden tail",
    ]
    f = finding(
        anchor={"quote": "line2 hidden tail"},
        original_text="line2 hidden tail",
        recommended_text="rev",
    )
    items = delivery._resolve_docx_items(data, [f])
    assert items[0]["status"] == "located"
