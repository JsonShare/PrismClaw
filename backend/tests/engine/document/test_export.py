"""真实 OfficeCLI 导出的 OOXML、排版主题、审阅 mark 与 PDF 环境边界。"""

from __future__ import annotations

import io
import shutil
import zipfile
from unittest.mock import patch

import pytest

from prismclaw.engine.document.export import to_docx
from prismclaw.engine.document.export.ooxml import ExportError
from prismclaw.lib.office.convert import ConvertError, convert_bytes


def _parts(docx_bytes: bytes) -> tuple[str, str]:
    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
        assert "word/document.xml" in zf.namelist()
        assert "[Content_Types].xml" in zf.namelist()
        return (
            zf.read("word/document.xml").decode("utf-8"),
            zf.read("word/styles.xml").decode("utf-8"),
        )


def _text(text: str, **marks) -> dict:
    mark_list = [{"type": name, **attrs} for name, attrs in marks.items()]
    node = {"type": "text", "text": text}
    if mark_list:
        node["marks"] = mark_list
    return node


def _p(*children: dict) -> dict:
    return {"type": "paragraph", "content": list(children)}


def _doc(*blocks: dict) -> dict:
    return {"type": "doc", "content": list(blocks)}


def test_docx_is_real_ooxml_with_cjk_and_styles():
    content = _doc(
        {"type": "heading", "attrs": {"level": 1}, "content": [_text("股权转让纠纷民事起诉状")]},
        _p(_text("正文 ", bold={}), _text("粗体"), _text(" 与 "), _text("代码", code={})),
        {"type": "table", "content": [{"type": "tableRow", "content": [
            {"type": "tableHeader", "content": [_p(_text("项"))]},
            {"type": "tableHeader", "content": [_p(_text("值"))]},
        ]}, {"type": "tableRow", "content": [
            {"type": "tableCell", "content": [_p(_text("甲"))]},
            {"type": "tableCell", "content": [_p(_text("1"))]},
        ]}]},
        {"type": "bulletList", "content": [
            {"type": "listItem", "content": [_p(_text("第一条"))]},
            {"type": "listItem", "content": [_p(_text("第二条"))]},
        ]},
        {"type": "blockquote", "content": [_p(_text("引用说明"))]},
        {"type": "codeBlock", "content": [_text("print(1)")]},
        {"type": "horizontalRule"},
    )
    docx_bytes, degraded = to_docx(content, theme="light")
    assert degraded == []
    assert docx_bytes[:2] == b"PK"
    document_xml, styles_xml = _parts(docx_bytes)
    assert "股权转让纠纷民事起诉状" in document_xml
    assert "w:tbl" in document_xml
    assert "粗体" in document_xml and "代码" in document_xml
    assert "仿宋_GB2312" in styles_xml
    assert "1F242B" in styles_xml
    assert 'w:styleId="Heading1"' in styles_xml


def test_review_marks_not_rendered_as_highlight():
    content = _doc(_p(
        _text("保留", insertion={}),
        _text("删除", deletion={}),
        _text("加粗", bold={}),
    ))
    docx_bytes, _ = to_docx(content)
    document_xml, _ = _parts(docx_bytes)
    assert "保留" in document_xml and "删除" in document_xml and "加粗" in document_xml
    assert "w:highlight" not in document_xml
    assert "<w:b" in document_xml


def test_document_typography_matches_legal_reference():
    content = _doc(
        {"type": "heading", "attrs": {"level": 1}, "content": [_text("标题")]},
        {"type": "heading", "attrs": {"level": 2}, "content": [_text("一、基本信息")]},
        _p(_text("这是一段正文。")),
        {"type": "table", "content": [{"type": "tableRow", "content": [
            {"type": "tableHeader", "content": [_p(_text("项"))]},
            {"type": "tableHeader", "content": [_p(_text("值"))]},
        ]}, {"type": "tableRow", "content": [
            {"type": "tableCell", "content": [_p(_text("甲"))]},
            {"type": "tableCell", "content": [_p(_text("1"))]},
        ]}]},
    )
    docx_bytes, _ = to_docx(content)
    document_xml, styles_xml = _parts(docx_bytes)
    assert 'w:styleId="Heading2"' in styles_xml
    assert 'w:styleId="Heading3"' in styles_xml
    assert "w:keepNext" in styles_xml
    assert "仿宋_GB2312" in styles_xml
    assert "SimHei" in styles_xml
    assert "方正小标宋简体" in styles_xml
    assert 'w:pgSz w:w="11906" w:h="16838"' in document_xml
    assert 'w:firstLine="560"' in document_xml
    assert 'w:firstLineChars="200"' in document_xml
    assert 'w:val="both"' in styles_xml
    assert 'w:val="center"' in styles_xml
    assert 'w:left="1440"' in document_xml
    assert "F9F9F9" in document_xml
    assert "E7E7E7" in document_xml
    assert 'w:sz w:val="30"' in styles_xml
    assert 'w:line="360" w:lineRule="auto"' in styles_xml
    assert 'w:sz w:val="28"' in styles_xml
    assert 'w:color w:val="1F242B"' in styles_xml
    assert 'w:b w:val="false"' in styles_xml


def test_dark_theme_uses_distinct_print_tokens():
    content = _doc(
        {"type": "heading", "attrs": {"level": 1}, "content": [_text("标题")]},
        _p(_text("正文")),
    )
    _, light_styles = _parts(to_docx(content, theme="light")[0])
    _, dark_styles = _parts(to_docx(content, theme="dark")[0])
    assert "1F242B" in light_styles
    assert "4A90D9" in dark_styles
    assert light_styles != dark_styles


def test_link_is_real_relationship_and_image_is_only_degradation():
    content = _doc(
        _p(_text("链接", link={"attrs": {"href": "https://example.com"}})),
        {"type": "image", "attrs": {"src": "a.png"}},
    )
    docx_bytes, degraded = to_docx(content)
    assert degraded == ["image"]
    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
        document_xml = zf.read("word/document.xml").decode("utf-8")
        rels = zf.read("word/_rels/document.xml.rels").decode("utf-8")
    assert "<w:hyperlink" in document_xml
    assert "https://example.com" in rels
    assert "[图片：图片]" in document_xml


def test_officecli_missing_is_typed():
    with patch("prismclaw.engine.document.export.office.shutil.which", return_value=None):
        with pytest.raises(ExportError, match="officecli"):
            to_docx({"type": "doc", "content": []})


def test_soffice_missing_is_typed_not_silent():
    with patch("prismclaw.lib.office.convert.soffice_path", return_value=None):
        with pytest.raises(ConvertError) as exc:
            convert_bytes(b"not-a-docx", "x.docx")
    assert exc.value.kind == "missing"


def test_pdf_has_selectable_text_layer():
    if not shutil.which("officecli"):
        pytest.skip("officecli not installed")
    content = _doc(_p(_text("PDF 文本层")))
    docx_bytes, _ = to_docx(content)
    try:
        pdf_bytes = convert_bytes(docx_bytes, "prismdoc.docx", "pdf")
    except ConvertError as exc:
        pytest.skip(f"LibreOffice/soffice 不可用，PDF 文本层未验证: {exc}")
    assert pdf_bytes[:4] == b"%PDF"
    assert b"/Font" in pdf_bytes


def test_strike_highlight_and_underline_are_real_ooxml_without_degradation():
    content = _doc(_p(
        _text("A "),
        _text("删除线", strike={}),
        _text(" B "),
        _text("高亮", highlight={}),
        _text(" C "),
        _text("下划线", underline={}),
    ))
    docx_bytes, degraded = to_docx(content)
    document_xml, _ = _parts(docx_bytes)
    assert "w:strike" in document_xml
    assert "~~" not in document_xml
    assert "==" not in document_xml
    assert "高亮" in document_xml and "下划线" in document_xml
    assert degraded == []
