"""P4 / C11 可证伪验收：officecli 真 OOXML、CJK 字体、主题令牌、
审阅 mark 剥离、EXPORT_DEGRADED 记账、PDF 文本层。

不再 import python-docx：文档结构直接用 zipfile 验 XML。
"""

from __future__ import annotations

import io
import shutil
import zipfile
from unittest.mock import patch

import pytest

from prismclaw.engine.document.export import to_docx
from prismclaw.engine.document.export.ooxml import ExportError
from prismclaw.engine.document.markdown import markdown_to_nodes
from prismclaw.lib.office.convert import ConvertError, convert_bytes

MD = (
    "# 股权转让纠纷民事起诉状\n\n"
    "正文 **粗体** 与 `代码`。\n\n"
    "| 项 | 值 |\n|---|---|\n| 甲 | 1 |\n\n"
    "- 第一条\n- 第二条\n\n"
    "> 引用说明\n\n"
    "```py\nprint(1)\n```\n\n"
    "---\n"
)


def _parts(docx_bytes: bytes) -> tuple[str, str]:
    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
        names = zf.namelist()
        assert "word/document.xml" in names
        assert "[Content_Types].xml" in names
        return (
            zf.read("word/document.xml").decode("utf-8"),
            zf.read("word/styles.xml").decode("utf-8"),
        )


def test_docx_is_real_ooxml_with_cjk_and_styles():
    content, _ = markdown_to_nodes(MD)
    docx_bytes, degraded = to_docx(content, theme="light")
    assert degraded == []
    assert docx_bytes[:2] == b"PK"
    document_xml, styles_xml = _parts(docx_bytes)
    assert "股权转让纠纷民事起诉状" in document_xml
    assert "w:tbl" in document_xml            # 真表格，不是文本伪装
    assert "粗体" in document_xml and "代码" in document_xml
    assert "仿宋_GB2312" in styles_xml         # 中文法律文书正文字体槽
    assert "1F242B" in styles_xml             # 服务端打印令牌
    assert 'w:styleId="Heading1"' in styles_xml


def test_review_marks_not_rendered_as_highlight():
    content = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "attrs": {"nodeId": "n_001"},
                "content": [
                    {"type": "text", "text": "保留", "marks": [{"type": "insertion"}]},
                    {"type": "text", "text": "删除", "marks": [{"type": "deletion"}]},
                    {"type": "text", "text": "加粗", "marks": [{"type": "bold"}]},
                ],
            }
        ],
    }
    docx_bytes, _ = to_docx(content)
    document_xml, _ = _parts(docx_bytes)
    assert "保留" in document_xml and "删除" in document_xml and "加粗" in document_xml
    assert "w:highlight" not in document_xml  # 审阅态不带入交付文档
    assert "<w:b" in document_xml             # bold 是排版 mark，保留


def test_document_typography_matches_legal_reference():
    """中文法律文书版式：仿宋正文 / 黑体标题 / 28pt 首行缩进 / 72pt 页边距 / 隔行表格。"""
    content, _ = markdown_to_nodes(
        "# 标题\n\n## 一、基本信息\n\n这是一段正文。\n\n"
        "| 项 | 值 |\n|---|---|\n| 甲 | 1 |\n"
    )
    docx_bytes, _ = to_docx(content)
    document_xml, styles_xml = _parts(docx_bytes)
    assert 'w:styleId="Heading2"' in styles_xml
    assert 'w:styleId="Heading3"' in styles_xml
    assert 'w:keepNext' in styles_xml
    assert "仿宋_GB2312" in styles_xml
    assert "SimHei" in styles_xml
    assert "方正小标宋简体" in styles_xml
    assert 'w:pgSz w:w="11906" w:h="16838"' in document_xml  # A4 页面尺寸由契约显式写入
    assert 'w:firstLine="560"' in document_xml       # 28pt 首行缩进
    assert 'w:val="both"' in document_xml            # 两端对齐
    assert 'w:val="center"' in document_xml          # 主标题居中
    assert 'w:left="1440"' in document_xml           # 72pt 页边距
    assert "F9F9F9" in document_xml                  # 表格隔行浅灰底
    assert "E7E7E7" in document_xml                  # 表格发丝边框
    assert 'w:sz w:val="30"' in document_xml         # 15pt 分节标题


def test_dark_theme_uses_distinct_print_tokens():
    content, _ = markdown_to_nodes("# 标题\n\n正文\n")
    _, light_styles = _parts(to_docx(content, theme="light")[0])
    _, dark_styles = _parts(to_docx(content, theme="dark")[0])
    assert "1F242B" in light_styles
    assert "4A90D9" in dark_styles
    assert light_styles != dark_styles


def test_link_and_image_are_reported_as_degraded():
    content = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "attrs": {"nodeId": "n_001"},
                "content": [
                    {
                        "type": "text",
                        "text": "链接",
                        "marks": [
                            {"type": "link", "attrs": {"href": "https://example.com"}}
                        ],
                    }
                ],
            },
            {"type": "image", "attrs": {"nodeId": "n_002", "src": "a.png"}},
        ],
    }
    docx_bytes, degraded = to_docx(content)
    assert degraded == ["image", "link"]
    assert docx_bytes[:2] == b"PK"


def test_officecli_missing_is_typed():
    with patch(
        "prismclaw.engine.document.export.ooxml.shutil.which", return_value=None
    ):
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
    content, _ = markdown_to_nodes(MD)
    docx_bytes, _ = to_docx(content)
    try:
        pdf_bytes = convert_bytes(docx_bytes, "prismdoc.docx", "pdf")
    except ConvertError as e:
        # 本机 soffice 是 Homebrew wrapper，目标 App 不存在时命令会失败；
        # 环境不可用时如实 skip，不把未验证项伪装成通过。
        pytest.skip(f"LibreOffice/soffice 不可用，PDF 文本层未验证: {e}")
    assert pdf_bytes[:4] == b"%PDF"
    assert b"/Font" in pdf_bytes  # 文本层，不是纯图片


def test_strike_is_real_ooxml_and_unsupported_marks_are_degraded():
    if not shutil.which("officecli"):
        pytest.skip("officecli not installed")
    content = {
        "type": "doc",
        "content": [{
            "type": "paragraph",
            "content": [
                {"type": "text", "text": "A "},
                {"type": "text", "text": "删除线", "marks": [{"type": "strike"}]},
                {"type": "text", "text": " B "},
                {"type": "text", "text": "高亮", "marks": [{"type": "highlight"}]},
                {"type": "text", "text": " C "},
                {"type": "text", "text": "下划线", "marks": [{"type": "underline"}]},
            ],
        }],
    }
    docx_bytes, degraded = to_docx(content)
    document_xml, _ = _parts(docx_bytes)
    assert "w:strike" in document_xml          # 真删除线，不是字面 ~~
    assert "~~" not in document_xml
    assert "==" not in document_xml            # ==高亮== 已剥成纯文本
    assert "高亮" in document_xml and "下划线" in document_xml
    assert degraded == ["highlight", "underline"]
