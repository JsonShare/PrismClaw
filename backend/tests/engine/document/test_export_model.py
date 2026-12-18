"""导出 IR 解析：直接构造 JSONContent，不经过 Markdown 解析。"""

from __future__ import annotations

from typing import Any

import pytest

from prismclaw.engine.document.export.model import (
    Break,
    ListBlock,
    Paragraph,
    normalize_link,
    parse_document,
)
from prismclaw.schema.shared.exceptions import UnsupportedContentError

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
    source = doc(
        {
            "type": "paragraph",
            "content": [
                {"type": "text", "text": "第一行"},
                {"type": "hardBreak"},
                {"type": "text", "text": "第二\n三行"},
            ],
        }
    )
    parsed = parse_document(source)
    assert paragraph_text(parsed.blocks[0]) == "第一行\v第二\v三行"
    assert sum(isinstance(part, Break) for part in parsed.blocks[0].parts) == 2


def test_empty_document_and_empty_paragraphs_are_distinct():
    assert parse_document(doc()).blocks == ()
    parsed = parse_document(doc(p("")))
    assert len(parsed.blocks) == 1
    assert paragraph_text(parsed.blocks[0]) == ""


def test_table_keeps_each_cell_paragraph_and_header_type():
    source = doc(
        {
            "type": "table",
            "content": [
                {
                    "type": "tableRow",
                    "content": [
                        {"type": "tableCell", "content": [p("数据一"), p("数据二")]},
                        {"type": "tableHeader", "content": [p("显式表头")]},
                    ],
                },
            ],
        }
    )
    table = parse_document(source).blocks[0]
    assert len(table.rows[0].cells[0].paragraphs) == 2
    assert table.rows[0].cells[0].header is False
    assert table.rows[0].cells[1].header is True


def test_list_start_and_task_state_are_structural():
    source = doc(
        {
            "type": "orderedList",
            "attrs": {"start": 3},
            "content": [
                {"type": "listItem", "content": [p("三")]},
            ],
        },
        {
            "type": "taskList",
            "content": [
                {"type": "taskItem", "attrs": {"checked": True}, "content": [p("完成")]},
            ],
        },
    )
    blocks = parse_document(source).blocks
    assert isinstance(blocks[0], ListBlock) and blocks[0].start == 3
    assert tuple(item.checked for item in blocks[1].items) == (True,)
    first = blocks[1].items[0].content[0]
    assert "[" not in paragraph_text(first)


def test_ordered_list_ignores_editor_item_numbers_and_uses_native_sequence():
    source = doc(
        {
            "type": "orderedList",
            "attrs": {"start": 1},
            "content": [
                {"type": "listItem", "attrs": {"number": 1}, "content": [p("一")]},
                {"type": "listItem", "attrs": {"number": 1}, "content": [p("二")]},
                {"type": "listItem", "attrs": {"number": 1}, "content": [p("三")]},
            ],
        }
    )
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


@pytest.mark.parametrize(
    "node",
    [
        {"type": "video", "attrs": {}},
        {
            "type": "paragraph",
            "content": [
                {"type": "text", "text": "x", "marks": [{"type": "mystery"}]},
            ],
        },
        {"type": "heading", "attrs": {"level": 1.5}, "content": []},
        {"type": "orderedList", "attrs": {"start": True}, "content": []},
        {"type": "orderedList", "attrs": {"start": 2**31}, "content": [p("超限")]},
        {"type": "orderedList", "attrs": {"start": 0}, "content": [p("零")]},
        {"type": "paragraph", "attrs": [], "content": []},
        {"type": "paragraph", "attrs": "", "content": []},
        {"type": "paragraph", "attrs": {"textAlign": []}, "content": []},
        {"type": "paragraph", "content": ""},
        {
            "type": "paragraph",
            "content": [
                {"type": "text", "text": "x", "marks": {}},
            ],
        },
        {
            "type": "paragraph",
            "content": [
                {"type": "text", "text": "x", "marks": [{"type": []}]},
            ],
        },
        {"type": "paragraph", "content": [{"text": "缺少 type"}]},
        {
            "type": "paragraph",
            "content": [
                {"type": "text", "text": "\b"},
            ],
        },
        {
            "type": "paragraph",
            "content": [
                {"type": "text", "text": chr(0xD800)},
            ],
        },
        {
            "type": "paragraph",
            "content": [
                {"type": "text", "text": "\ufffe"},
            ],
        },
        {
            "type": "paragraph",
            "content": [
                {
                    "type": "text",
                    "text": "重复链接",
                    "marks": [
                        {"type": "link", "attrs": {"href": "https://e.test/a"}},
                        {"type": "link", "attrs": {"href": "https://e.test/b"}},
                    ],
                },
            ],
        },
        {"type": "image", "attrs": {"alt": "图\b"}},
        {"type": "image", "attrs": {"alt": "外层"}, "content": [p("隐藏")]},
        {
            "type": "paragraph",
            "content": [
                {
                    "type": "text",
                    "text": "空白链接",
                    "marks": [
                        {"type": "link", "attrs": {"href": "   "}},
                    ],
                },
            ],
        },
        {
            "type": "paragraph",
            "content": [
                {
                    "type": "text",
                    "text": "裸锚点",
                    "marks": [
                        {"type": "link", "attrs": {"href": "#"}},
                    ],
                },
            ],
        },
        {"type": "horizontalRule", "content": [p("隐藏文字")]},
        {
            "type": "paragraph",
            "content": [
                {"type": "hardBreak", "content": [{"type": "text", "text": "隐藏"}]},
            ],
        },
        {
            "type": "paragraph",
            "content": [
                {
                    "type": "image",
                    "attrs": {"alt": "图"},
                    "content": [{"type": "text", "text": "隐藏"}],
                },
            ],
        },
        {"type": "paragraph", "content": [{"type": "text", "text": "隐藏", "content": []}]},
        {
            "type": "paragraph",
            "content": [
                {
                    "type": "text",
                    "text": "链接",
                    "marks": [
                        {"type": "link", "attrs": {"href": "https://e.test/\b"}},
                    ],
                },
            ],
        },
        {
            "type": "paragraph",
            "content": [
                {
                    "type": "text",
                    "text": "颜色",
                    "marks": [
                        {"type": "highlight", "attrs": {"color": "#zzzzzz"}},
                    ],
                },
            ],
        },
        {
            "type": "taskList",
            "content": [
                {"type": "listItem", "content": [p("类型错误")]},
            ],
        },
        {"type": "bulletList", "content": [{"type": "listItem", "content": []}]},
        {
            "type": "bulletList",
            "content": [
                {"type": "taskItem", "attrs": {"checked": True}, "content": [p("勾选会丢失")]},
            ],
        },
        {"type": "table", "content": [None]},
        {
            "type": "table",
            "content": [
                {
                    "type": "tableRow",
                    "content": [
                        {"type": "tableCell", "attrs": [], "content": [p("x")]},
                    ],
                }
            ],
        },
    ],
)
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


def test_merged_table_grid_preserves_spans_and_generates_vmerge_continuation():
    table_node = {
        "type": "table",
        "content": [
            {
                "type": "tableRow",
                "content": [
                    {
                        "type": "tableHeader",
                        "attrs": {"colspan": 2, "colwidth": [300, 180]},
                        "content": [p("合并表头")],
                    },
                    {"type": "tableHeader", "content": [p("第三列")]},
                ],
            },
            {
                "type": "tableRow",
                "content": [
                    {"type": "tableCell", "attrs": {"rowspan": 2}, "content": [p("纵向")]},
                    {"type": "tableCell", "content": [p("甲")]},
                    {"type": "tableCell", "content": [p("乙")]},
                ],
            },
            {
                "type": "tableRow",
                "content": [
                    {"type": "tableCell", "content": [p("丙")]},
                    {"type": "tableCell", "content": [p("丁")]},
                ],
            },
        ],
    }

    parsed = parse_document(doc(table_node))

    table = parsed.blocks[0]
    assert table.column_count == 3
    assert table.widths == (300, 180, 0)
    assert len(table.rows) == 3
    assert [len(row.cells) for row in table.rows] == [2, 3, 3]
    assert table.rows[1].cells[0].rowspan == 2
    assert table.rows[2].cells[0].rowspan is None
    assert table.rows[2].cells[0].paragraphs[0].parts == ()
    assert parsed.degraded == ()


def test_parallel_rowspans_and_horizontal_continuation_map_to_correct_origins():
    table_node = {
        "type": "table",
        "content": [
            {
                "type": "tableRow",
                "content": [
                    {"type": "tableCell", "attrs": {"rowspan": 2}, "content": [p("左纵")]},
                    {
                        "type": "tableCell",
                        "attrs": {"colspan": 2, "rowspan": 2},
                        "content": [p("中间跨两行两列")],
                    },
                    {"type": "tableCell", "attrs": {"rowspan": 2}, "content": [p("右纵")]},
                ],
            },
            # All cells in this row are covered; ProseMirror may omit them.
            {"type": "tableRow", "content": []},
        ],
    }

    parsed = parse_document(doc(table_node))

    row = parsed.blocks[0].rows[1]
    assert [cell.rowspan for cell in row.cells] == [None, None, None]
    assert [cell.colspan for cell in row.cells] == [1, 2, 1]
    assert [cell.paragraphs[0].parts for cell in row.cells] == [(), (), ()]


def test_tiptap_default_null_colwidth_is_accepted():
    table_node = {
        "type": "table",
        "content": [
            {
                "type": "tableRow",
                "content": [
                    {
                        "type": "tableCell",
                        "attrs": {"colspan": 1, "rowspan": 1, "colwidth": None},
                        "content": [p("A")],
                    },
                    {
                        "type": "tableCell",
                        "attrs": {"colspan": 1, "rowspan": 1, "colwidth": None},
                        "content": [p("B")],
                    },
                ],
            }
        ],
    }
    parsed = parse_document(doc(table_node))
    assert parsed.blocks[0].widths == (0, 0)


def test_rowspan_three_keeps_origin_for_every_continuation_row():
    table_node = {
        "type": "table",
        "content": [
            {
                "type": "tableRow",
                "content": [
                    {"type": "tableCell", "attrs": {"rowspan": 3}, "content": [p("纵向三行")]},
                    {"type": "tableCell", "content": [p("甲")]},
                ],
            },
            {"type": "tableRow", "content": [{"type": "tableCell", "content": [p("乙")]}]},
            {"type": "tableRow", "content": [{"type": "tableCell", "content": [p("丙")]}]},
        ],
    }
    parsed = parse_document(doc(table_node))
    rows = parsed.blocks[0].rows
    assert len(rows) == 3
    for row in rows[1:]:
        continuation = row.cells[0]
        assert continuation.rowspan is None
        assert continuation.header is False
        assert continuation.paragraphs[0].parts == ()
    assert (
        sum("纵向三行" in paragraph_text(cell.paragraphs[0]) for row in rows for cell in row.cells)
        == 1
    )


def test_multiparagraph_cell_keeps_paragraphs_and_header_state():
    node = {
        "type": "table",
        "content": [
            {
                "type": "tableRow",
                "content": [
                    {"type": "tableHeader", "content": [p("表头一"), p("表头二")]},
                ],
            },
            {
                "type": "tableRow",
                "content": [
                    {"type": "tableCell", "content": [p("正文一"), p("正文二"), p("正文三")]},
                ],
            },
        ],
    }
    table = parse_document(doc(node)).blocks[0]
    assert len(table.rows) == 2
    assert [len(cell.paragraphs) for row in table.rows for cell in row.cells] == [2, 3]
    assert table.rows[0].cells[0].header is True
    assert table.rows[1].cells[0].header is False


def test_nested_table_is_explicitly_unsupported_not_flattened():
    nested = {
        "type": "table",
        "content": [
            {
                "type": "tableRow",
                "content": [
                    {"type": "tableCell", "content": [p("嵌套内容")]},
                ],
            }
        ],
    }
    outer = {
        "type": "table",
        "content": [
            {
                "type": "tableRow",
                "content": [
                    {"type": "tableCell", "content": [nested]},
                ],
            }
        ],
    }
    with pytest.raises(UnsupportedContentError, match="expected paragraph"):
        parse_document(doc(outer))


@pytest.mark.parametrize("width", [float("nan"), float("inf"), 0, -1])
def test_invalid_colwidth_fails_closed(width):
    table_node = {
        "type": "table",
        "content": [
            {
                "type": "tableRow",
                "content": [
                    {
                        "type": "tableCell",
                        "attrs": {"colwidth": [width]},
                        "content": [p("A")],
                    }
                ],
            }
        ],
    }
    with pytest.raises(UnsupportedContentError):
        parse_document(doc(table_node))


@pytest.mark.parametrize(
    "rows",
    [
        # First row establishes two columns; second row only covers one.
        [
            [{"content": [p("A")]}, {"content": [p("B")]}],
            [{"content": [p("C")]}],
        ],
        # Horizontal span exceeds the declared grid.
        [
            [{"content": [p("A")]}, {"content": [p("B")]}],
            [{"attrs": {"colspan": 3}, "content": [p("C")]}],
        ],
        # Rowspan extends beyond the supplied rows.
        [
            [{"attrs": {"rowspan": 2}, "content": [p("A")]}, {"content": [p("B")]}],
        ],
    ],
)
def test_invalid_or_incomplete_table_grid_fails_closed(rows):
    table_node = {
        "type": "table",
        "content": [
            {"type": "tableRow", "content": [{"type": "tableCell", **cell} for cell in row]}
            for row in rows
        ],
    }
    with pytest.raises(UnsupportedContentError):
        parse_document(doc(table_node))


def test_inline_image_and_colspan_keep_text_without_layout_degradation():
    parsed = parse_document(
        doc(
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "前"},
                    {"type": "image", "attrs": {"alt": "截图"}},
                    {"type": "text", "text": "后"},
                ],
            },
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [
                            {
                                "type": "tableCell",
                                "attrs": {"colspan": 2},
                                "content": [p("保留文字")],
                            },
                            {"type": "tableCell", "content": []},
                        ],
                    }
                ],
            },
        )
    )
    assert parsed.degraded == ("image",)
    assert "截图" in paragraph_text(parsed.blocks[0])
    cell = parsed.blocks[1].rows[0].cells[0]
    assert paragraph_text(cell.paragraphs[0]) == "保留文字"
    assert len(parsed.blocks[1].rows[0].cells[1].paragraphs) == 1
