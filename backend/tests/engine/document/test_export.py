"""真实 OfficeCLI 导出的 OOXML、排版主题、审阅 mark 与 PDF 环境边界。"""

from __future__ import annotations

import io
import shutil
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from prismclaw.engine.document.export import to_docx
from prismclaw.engine.document.export.compile import _resolve_grid_twips
from prismclaw.engine.document.export.model import UnsupportedContentError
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
        {
            "type": "table",
            "content": [
                {
                    "type": "tableRow",
                    "content": [
                        {"type": "tableHeader", "content": [_p(_text("项"))]},
                        {"type": "tableHeader", "content": [_p(_text("值"))]},
                    ],
                },
                {
                    "type": "tableRow",
                    "content": [
                        {"type": "tableCell", "content": [_p(_text("甲"))]},
                        {"type": "tableCell", "content": [_p(_text("1"))]},
                    ],
                },
            ],
        },
        {
            "type": "bulletList",
            "content": [
                {"type": "listItem", "content": [_p(_text("第一条"))]},
                {"type": "listItem", "content": [_p(_text("第二条"))]},
            ],
        },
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


def test_horizontal_rule_ooxml_has_spacing_and_validates(tmp_path: Path):
    from lxml import etree

    content = _doc(_p(_text("上文")), {"type": "horizontalRule"}, _p(_text("下文")))
    docx_bytes, degraded = to_docx(content, theme="light")
    assert degraded == []
    path = tmp_path / "hr-spacing.docx"
    path.write_bytes(docx_bytes)
    with zipfile.ZipFile(path) as package:
        root = etree.fromstring(package.read("word/document.xml"))
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    border = root.find(".//w:p/w:pPr/w:pBdr/w:bottom", ns)
    assert border is not None
    assert border.get(f"{{{ns['w']}}}space") == "6"
    paragraph = border.getparent().getparent().getparent()
    spacing = paragraph.find("w:pPr/w:spacing", ns)
    assert spacing is not None
    assert spacing.get(f"{{{ns['w']}}}before") == "200"
    assert spacing.get(f"{{{ns['w']}}}after") == "240"
    assert spacing.get(f"{{{ns['w']}}}line") == "240"
    assert spacing.get(f"{{{ns['w']}}}lineRule") == "auto"


def test_merged_table_is_real_ooxml_with_gridspan_vmerge_and_widths():
    content = _doc(
        {
            "type": "table",
            "content": [
                {
                    "type": "tableRow",
                    "content": [
                        {
                            "type": "tableHeader",
                            "attrs": {"colspan": 2, "colwidth": [300, 180]},
                            "content": [_p(_text("合并表头"))],
                        },
                        {"type": "tableHeader", "content": [_p(_text("第三列"))]},
                    ],
                },
                {
                    "type": "tableRow",
                    "content": [
                        {
                            "type": "tableCell",
                            "attrs": {"rowspan": 2},
                            "content": [_p(_text("纵向"))],
                        },
                        {"type": "tableCell", "content": [_p(_text("甲"))]},
                        {"type": "tableCell", "content": [_p(_text("乙"))]},
                    ],
                },
                {
                    "type": "tableRow",
                    "content": [
                        {"type": "tableCell", "content": [_p(_text("丙"))]},
                        {"type": "tableCell", "content": [_p(_text("丁"))]},
                    ],
                },
            ],
        },
    )

    docx_bytes, degraded = to_docx(content)

    assert degraded == []
    document_xml, _ = _parts(docx_bytes)
    assert 'w:gridSpan w:val="2"' in document_xml
    assert 'w:vMerge w:val="restart"' in document_xml
    # OfficeCLI serializes continuation as bare <w:vMerge/>, equivalent to
    # w:val="continue" in OOXML.
    assert "<w:vMerge />" in document_xml or "<w:vMerge/>" in document_xml
    assert 'w:gridCol w:w="4500"' in document_xml
    assert 'w:gridCol w:w="2700"' in document_xml
    assert 'w:gridCol w:w="1826"' in document_xml
    assert "合并表头" in document_xml and "纵向" in document_xml
    assert document_xml.count("<w:tr>") == 3
    # The vertical continuation cell is empty; its generated paragraph is not
    # allowed to duplicate the origin text.
    assert document_xml.count("纵向") == 1


def test_long_and_multiparagraph_table_preserves_rows_and_repeats_header():
    rows = [
        {
            "type": "tableRow",
            "content": [
                {"type": "tableHeader", "content": [_p(_text("章节"))]},
                {"type": "tableHeader", "content": [_p(_text("说明")), _p(_text("补充"))]},
                {"type": "tableHeader", "content": [_p(_text("状态"))]},
            ],
        }
    ]
    for index in range(40):
        rows.append(
            {
                "type": "tableRow",
                "content": [
                    {"type": "tableCell", "content": [_p(_text(f"第{index + 1}行"))]},
                    {
                        "type": "tableCell",
                        "content": [
                            _p(_text(f"说明{index + 1}第一段")),
                            _p(_text(f"说明{index + 1}第二段")),
                        ],
                    },
                    {"type": "tableCell", "content": [_p(_text("待核"))]},
                ],
            }
        )

    docx_bytes, degraded = to_docx(_doc({"type": "table", "content": rows}))

    assert degraded == []
    document_xml, _ = _parts(docx_bytes)
    assert document_xml.count("<w:tr>") == 41
    assert "w:tblHeader" in document_xml
    assert "说明40第二段" in document_xml
    assert document_xml.count("说明1第一段") == 1


def test_grid_width_boundaries_reject_overflow_and_zero_width_columns():
    with pytest.raises(UnsupportedContentError, match="exceed"):
        _resolve_grid_twips([9027])
    with pytest.raises(UnsupportedContentError, match="insufficient"):
        _resolve_grid_twips([9026, 0])
    widths = _resolve_grid_twips([4500, 2700, 0])
    assert widths == (4500, 2700, 1826)
    assert all(width > 0 for width in widths)


def test_review_marks_not_rendered_as_highlight():
    content = _doc(
        _p(
            _text("保留", insertion={}),
            _text("删除", deletion={}),
            _text("加粗", bold={}),
        )
    )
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
        {
            "type": "table",
            "content": [
                {
                    "type": "tableRow",
                    "content": [
                        {"type": "tableHeader", "content": [_p(_text("项"))]},
                        {"type": "tableHeader", "content": [_p(_text("值"))]},
                    ],
                },
                {
                    "type": "tableRow",
                    "content": [
                        {"type": "tableCell", "content": [_p(_text("甲"))]},
                        {"type": "tableCell", "content": [_p(_text("1"))]},
                    ],
                },
            ],
        },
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


@pytest.mark.render
def test_pdf_has_selectable_text_layer():
    if not shutil.which("officecli"):
        pytest.fail("officecli is required for the PDF text-layer test")
    content = _doc(_p(_text("PDF 文本层")))
    docx_bytes, _ = to_docx(content)
    pdf_bytes = convert_bytes(docx_bytes, "prismdoc.docx", "pdf")
    assert pdf_bytes[:4] == b"%PDF"
    assert b"/Font" in pdf_bytes


def test_strike_highlight_and_underline_are_real_ooxml_without_degradation():
    content = _doc(
        _p(
            _text("A "),
            _text("删除线", strike={}),
            _text(" B "),
            _text("高亮", highlight={}),
            _text(" C "),
            _text("下划线", underline={}),
        )
    )
    docx_bytes, degraded = to_docx(content)
    document_xml, _ = _parts(docx_bytes)
    assert "w:strike" in document_xml
    assert "~~" not in document_xml
    assert "==" not in document_xml
    assert "高亮" in document_xml and "下划线" in document_xml
    assert degraded == []
