"""导出 IR 与内容指纹：直接构造 JSONContent，不经过 Markdown 解析。"""

from __future__ import annotations

import pytest

from prismclaw.engine.document.export.model import (
    normalize_link,
    Break,
    ListBlock,
    Paragraph,
    Run,
    UnsupportedContentError,
    content_fingerprint,
    parse_document,
)


def p(text: str, **attrs):
    return {"type": "paragraph", "attrs": attrs, "content": [{"type": "text", "text": text}]}


def doc(*blocks):
    return {"type": "doc", "content": list(blocks)}


def test_literal_markdown_and_whitespace_are_content():
    source = doc(p("  [不是链接](https://example.com) *保留星号*  "))
    parsed = parse_document(source)
    paragraph = parsed.blocks[0]
    assert isinstance(paragraph, Paragraph)
    assert paragraph.text == "  [不是链接](https://example.com) *保留星号*  "
    assert content_fingerprint(parsed)["blocks"][0]["links"] == []


def test_hard_break_and_text_newline_share_semantics():
    source = doc({"type": "paragraph", "content": [
        {"type": "text", "text": "第一行"},
        {"type": "hardBreak"},
        {"type": "text", "text": "第二\n三行"},
    ]})
    parsed = parse_document(source)
    assert parsed.blocks[0].text == "第一行\v第二\v三行"
    assert sum(isinstance(part, Break) for part in parsed.blocks[0].parts) == 2


def test_empty_document_and_empty_paragraphs_are_distinct():
    assert parse_document(doc()).blocks == ()
    parsed = parse_document(doc(p("")))
    assert len(parsed.blocks) == 1
    assert parsed.blocks[0].text == ""


def test_table_keeps_each_cell_paragraph_and_header_type():
    source = doc({"type": "table", "content": [
        {"type": "tableRow", "content": [
            {"type": "tableCell", "content": [p("数据一"), p("数据二")]},
            {"type": "tableHeader", "content": [p("显式表头")]},
        ]},
    ]})
    table = parse_document(source).blocks[0]
    assert len(table.rows[0].cells[0].paragraphs) == 2
    assert table.rows[0].cells[0].header is False
    assert table.rows[0].cells[1].header is True


def test_list_start_and_task_state_are_structural():
    source = doc({"type": "orderedList", "attrs": {"start": 3}, "content": [
        {"type": "listItem", "content": [p("三")]},
    ]}, {"type": "taskList", "content": [
        {"type": "taskItem", "attrs": {"checked": True}, "content": [p("完成")]},
    ]})
    blocks = parse_document(source).blocks
    assert isinstance(blocks[0], ListBlock) and blocks[0].start == 3
    assert tuple(item.checked for item in blocks[1].items) == (True,)
    first = blocks[1].items[0].content[0]
    assert "[" not in first.text


def test_image_is_explicit_placeholder_and_degradation():
    parsed = parse_document(doc({"type": "image", "attrs": {"src": "x.png", "alt": "示意图"}}))
    assert parsed.degraded == ("image",)
    assert "示意图" in parsed.blocks[0].text


@pytest.mark.parametrize("node", [
    {"type": "video", "attrs": {}},
    {"type": "paragraph", "content": [{"type": "text", "text": "x", "marks": [{"type": "mystery"}]}]},
])
def test_unknown_or_unsupported_content_fails_closed(node):
    with pytest.raises(UnsupportedContentError):
        parse_document(doc(node))


def test_link_normalization_preserves_reserved_character_escapes():
    assert normalize_link("https://e.test/a%20b") == "https://e.test/a b"
    assert normalize_link("https://e.test/%E8%AF%89%E7%8A%B6") == "https://e.test/诉状"
    assert normalize_link("https://e.test/a%2Fb%3Fx%3D1") == "https://e.test/a%2Fb%3Fx%3D1"
    assert normalize_link("https://e.test/a/b?x=1") != normalize_link(
        "https://e.test/a%2Fb%3Fx%3D1"
    )
    assert normalize_link("https://e.test/%FF/%C3%28") == "https://e.test/%FF/%C3%28"
    assert normalize_link("https://e.test/100%") == "https://e.test/100%"


def test_inline_image_and_sized_cell_keep_text_with_explicit_layout_degradation():
    parsed = parse_document(doc({"type": "paragraph", "content": [
        {"type": "text", "text": "前"},
        {"type": "image", "attrs": {"alt": "截图"}},
        {"type": "text", "text": "后"},
    ]}, {"type": "table", "content": [{"type": "tableRow", "content": [
        {"type": "tableCell", "attrs": {"colspan": 2}, "content": [p("保留文字")]},
        {"type": "tableCell", "content": []},
    ]}]}))
    assert parsed.degraded == ("image", "table_layout")
    assert "截图" in parsed.blocks[0].text
    cell = parsed.blocks[1].rows[0].cells[0]
    assert cell.paragraphs[0].text == "保留文字"
    assert len(parsed.blocks[1].rows[0].cells[1].paragraphs) == 1


def test_fingerprint_ignores_editor_ids_and_run_splits():
    a = parse_document(doc({"type": "paragraph", "attrs": {"nodeId": "a"}, "content": [
        {"type": "text", "text": "同一"}, {"type": "text", "text": "文本"},
    ]}))
    b = parse_document(doc({"type": "paragraph", "attrs": {"nodeId": "b"}, "content": [
        {"type": "text", "text": "同一文本"},
    ]}))
    assert content_fingerprint(a) == content_fingerprint(b)


def test_fingerprint_detects_missing_text_break_and_cell_paragraph():
    base = parse_document(doc({"type": "table", "content": [{"type": "tableRow", "content": [
        {"type": "tableCell", "content": [p("一"), p("二")]},
    ]}]}))
    missing_paragraph = parse_document(doc({"type": "table", "content": [{"type": "tableRow", "content": [
        {"type": "tableCell", "content": [p("一")]},
    ]}]}))
    assert content_fingerprint(base) != content_fingerprint(missing_paragraph)

    broken = Paragraph((Run("一"), Break(), Run("二")))
    joined = Paragraph((Run("一二"),))
    assert broken.text != joined.text
