"""导出 IR 解析：直接构造 JSONContent，不经过 Markdown 解析。"""

from __future__ import annotations

from typing import Any

import pytest

from prismclaw.engine.document.export.model import (
    Break,
    ListBlock,
    Paragraph,
    UnsupportedContentError,
    normalize_link,
    parse_document,
)

JSON = dict[str, Any]


def p(text: str, **attrs: Any) -> JSON:
    return {"type": "paragraph", "attrs": attrs, "content": [{"type": "text", "text": text}]}


def doc(*blocks: JSON) -> JSON:
    return {"type": "doc", "content": list(blocks)}


def paragraph_text(paragraph: Paragraph) -> str:
    return "".join("\v" if isinstance(part, Break) else part.text for part in paragraph.parts)


def test_literal_markdown_and_whitespace_are_content():
    parsed = parse_document(doc(p("  [不是链接](https://example.com) *保留星号*  ")))
    paragraph = parsed.blocks[0]
    assert isinstance(paragraph, Paragraph)
    assert paragraph_text(paragraph) == "  [不是链接](https://example.com) *保留星号*  "


def test_hard_break_and_text_newline_share_semantics():
    source = doc({"type": "paragraph", "content": [
        {"type": "text", "text": "第一行"},
        {"type": "hardBreak"},
        {"type": "text", "text": "第二\n三行"},
    ]})
    parsed = parse_document(source)
    assert paragraph_text(parsed.blocks[0]) == "第一行\v第二\v三行"
    assert sum(isinstance(part, Break) for part in parsed.blocks[0].parts) == 2


def test_empty_document_and_empty_paragraphs_are_distinct():
    assert parse_document(doc()).blocks == ()
    parsed = parse_document(doc(p("")))
    assert len(parsed.blocks) == 1
    assert paragraph_text(parsed.blocks[0]) == ""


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
    assert "[" not in paragraph_text(first)


def test_ordered_list_ignores_editor_item_numbers_and_uses_native_sequence():
    source = doc({"type": "orderedList", "attrs": {"start": 1}, "content": [
        {"type": "listItem", "attrs": {"number": 1}, "content": [p("一")]},
        {"type": "listItem", "attrs": {"number": 1}, "content": [p("二")]},
        {"type": "listItem", "attrs": {"number": 1}, "content": [p("三")]},
    ]})
    block = parse_document(source).blocks[0]
    assert isinstance(block, ListBlock)
    assert block.start == 1
    assert len(block.items) == 3


def test_more_than_nine_nested_list_levels_fail_before_officecli():
    node: JSON = p("最深层")
    for _ in range(10):
        node = {
            "type": "bulletList",
            "content": [{"type": "listItem", "content": [node]}],
        }
    with pytest.raises(UnsupportedContentError, match="at most 9 list levels"):
        parse_document(doc(node))


def test_image_is_explicit_placeholder_and_degradation():
    parsed = parse_document(doc({"type": "image", "attrs": {"src": "x.png", "alt": "示意图"}}))
    assert parsed.degraded == ("image",)
    assert "示意图" in paragraph_text(parsed.blocks[0])


@pytest.mark.parametrize("node", [
    {"type": "video", "attrs": {}},
    {"type": "paragraph", "content": [
        {"type": "text", "text": "x", "marks": [{"type": "mystery"}]},
    ]},
    {"type": "heading", "attrs": {"level": 1.5}, "content": []},
    {"type": "orderedList", "attrs": {"start": True}, "content": []},
    {"type": "orderedList", "attrs": {"start": 2**31}, "content": [p("超限")]},
    {"type": "orderedList", "attrs": {"start": 0}, "content": [p("零")]},
    {"type": "paragraph", "attrs": [], "content": []},
    {"type": "paragraph", "attrs": "", "content": []},
    {"type": "paragraph", "attrs": {"textAlign": []}, "content": []},
    {"type": "paragraph", "content": ""},
    {"type": "paragraph", "content": [
        {"type": "text", "text": "x", "marks": {}},
    ]},
    {"type": "paragraph", "content": [
        {"type": "text", "text": "x", "marks": [{"type": []}]},
    ]},
    {"type": "paragraph", "content": [{"text": "缺少 type"}]},
    {"type": "paragraph", "content": [
        {"type": "text", "text": "\b"},
    ]},
    {"type": "paragraph", "content": [
        {"type": "text", "text": chr(0xD800)},
    ]},
    {"type": "paragraph", "content": [
        {"type": "text", "text": "\ufffe"},
    ]},
    {"type": "paragraph", "content": [
        {"type": "text", "text": "重复链接", "marks": [
            {"type": "link", "attrs": {"href": "https://e.test/a"}},
            {"type": "link", "attrs": {"href": "https://e.test/b"}},
        ]},
    ]},
    {"type": "image", "attrs": {"alt": "图\b"}},
    {"type": "image", "attrs": {"alt": "外层"}, "content": [p("隐藏")]},
    {"type": "paragraph", "content": [
        {"type": "text", "text": "空白链接", "marks": [
            {"type": "link", "attrs": {"href": "   "}},
        ]},
    ]},
    {"type": "paragraph", "content": [
        {"type": "text", "text": "裸锚点", "marks": [
            {"type": "link", "attrs": {"href": "#"}},
        ]},
    ]},
    {"type": "horizontalRule", "content": [p("隐藏文字")]},
    {"type": "paragraph", "content": [
        {"type": "hardBreak", "content": [{"type": "text", "text": "隐藏"}]},
    ]},
    {"type": "paragraph", "content": [
        {"type": "image", "attrs": {"alt": "图"}, "content": [{"type": "text", "text": "隐藏"}]},
    ]},
    {"type": "paragraph", "content": [{"type": "text", "text": "隐藏", "content": []}]},
    {"type": "paragraph", "content": [
        {"type": "text", "text": "链接", "marks": [
            {"type": "link", "attrs": {"href": "https://e.test/\b"}},
        ]},
    ]},
    {"type": "paragraph", "content": [
        {"type": "text", "text": "颜色", "marks": [
            {"type": "highlight", "attrs": {"color": "#zzzzzz"}},
        ]},
    ]},
    {"type": "taskList", "content": [
        {"type": "listItem", "content": [p("类型错误")]},
    ]},
    {"type": "bulletList", "content": [{"type": "listItem", "content": []}]},
    {"type": "bulletList", "content": [
        {"type": "taskItem", "attrs": {"checked": True}, "content": [p("勾选会丢失")]},
    ]},
    {"type": "table", "content": [None]},
    {"type": "table", "content": [{"type": "tableRow", "content": [
        {"type": "tableCell", "attrs": [], "content": [p("x")]},
    ]}]},
])
def test_unknown_or_malformed_content_fails_closed(node: JSON):
    with pytest.raises(UnsupportedContentError):
        parse_document(doc(node))


@pytest.mark.parametrize("root", [None, [], "doc", 1])
def test_non_object_root_fails_closed(root):
    with pytest.raises(UnsupportedContentError, match="root must be a doc object"):
        parse_document(root)


def test_null_image_alt_uses_same_default_as_missing_alt():
    parsed = parse_document(doc({"type": "image", "attrs": {"alt": None}}))
    assert parsed.degraded == ("image",)
    assert paragraph_text(parsed.blocks[0]) == "[图片：图片]"


def test_image_alt_newline_becomes_hard_break_not_paragraph_boundary():
    parsed = parse_document(doc({"type": "image", "attrs": {"alt": "图\n注"}}))
    paragraph = parsed.blocks[0]
    assert isinstance(paragraph, Paragraph)
    assert paragraph_text(paragraph) == "[图片：图\v注]"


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
    assert "截图" in paragraph_text(parsed.blocks[0])
    cell = parsed.blocks[1].rows[0].cells[0]
    assert paragraph_text(cell.paragraphs[0]) == "保留文字"
    assert len(parsed.blocks[1].rows[0].cells[1].paragraphs) == 1
