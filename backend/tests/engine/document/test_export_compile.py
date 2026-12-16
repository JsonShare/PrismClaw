"""原生编译器测试：只检查命令语义与路径规划，不启动 officecli。"""

from __future__ import annotations

from typing import Any

from prismclaw.engine.document.export.compile import compile_document
from prismclaw.engine.document.export.model import parse_document
from prismclaw.engine.document.export.theme import LIGHT

JSON = dict[str, Any]


def p(text: str, **attrs: Any) -> JSON:
    return {"type": "paragraph", "attrs": attrs, "content": [{"type": "text", "text": text}]}


def doc(*blocks: JSON) -> JSON:
    return {"type": "doc", "content": list(blocks)}


def compile_source(source: JSON):
    return compile_document(parse_document(source), LIGHT)


def test_no_markdown_and_literal_text_is_verbatim():
    commands = compile_source(doc(p("[x](https://e.test) *原样*")))
    assert all(c.get("type") != "markdown" for c in commands)
    run = next(c for c in commands if c.get("type") == "run")
    assert run["props"]["text"] == "[x](https://e.test) *原样*"


def test_hard_break_is_a_separate_run():
    source = doc(
        {
            "type": "paragraph",
            "content": [
                {"type": "text", "text": "a"},
                {"type": "hardBreak"},
                {"type": "text", "text": "b"},
            ],
        }
    )
    commands = compile_source(source)
    breaks = [c for c in commands if c.get("type") == "run" and c["props"].get("text") == "\v"]
    assert len(breaks) == 1


def test_horizontal_rule_has_text_and_border_spacing():
    source = doc(
        p("上文"),
        {"type": "horizontalRule"},
        p("下文"),
    )
    commands = compile_source(source)
    rule = next(command for command in commands if command.get("path") == "/body/p[2]")
    props = rule["props"]
    assert props["pbdr.bottom"] == "single;6;BFBFBF;6"
    assert props["spaceBefore"] == "10pt"
    assert props["spaceAfter"] == "12pt"
    assert props["lineSpacing"] == "1x"
    assert props["firstLineIndent"] == "0pt"
    assert props["firstLineChars"] == 0


def test_link_is_native_hyperlink_with_href_and_marks():
    source = doc(
        {
            "type": "paragraph",
            "content": [
                {
                    "type": "text",
                    "text": "官网",
                    "marks": [
                        {"type": "link", "attrs": {"href": "https://example.com/a?x=1"}},
                        {"type": "bold"},
                    ],
                },
            ],
        }
    )
    commands = compile_source(source)
    link = next(c for c in commands if c.get("type") == "hyperlink")
    assert link["props"]["url"] == "https://example.com/a?x=1"
    assert link["props"]["text"] == "官网"
    run = next(c for c in commands if c.get("path") == "/body/p[1]/hyperlink[1]/r[1]")
    assert run["props"]["bold"] == "true"


def test_ordered_list_uses_explicit_numbering_start():
    source = doc(
        {
            "type": "orderedList",
            "attrs": {"start": 4},
            "content": [
                {"type": "listItem", "content": [p("四")]},
            ],
        }
    )
    commands = compile_source(source)
    num = next(c for c in commands if c.get("type") == "num")
    assert num["props"]["id"] >= 1000
    assert num["props"]["startOverride.0"] == 4
    paragraph = next(c for c in commands if c["command"] == "set" and c["path"] == "/body/p[1]")
    assert paragraph["props"]["numId"] == num["props"]["id"]


def test_task_uses_native_checkbox_not_text():
    source = doc(
        {
            "type": "taskList",
            "content": [
                {"type": "taskItem", "attrs": {"checked": True}, "content": [p("完成")]},
                {"type": "taskItem", "attrs": {"checked": False}, "content": [p("未完成")]},
            ],
        }
    )
    commands = compile_source(source)
    boxes = [c for c in commands if c.get("type") == "sdt"]
    assert [c["props"]["checked"] for c in boxes] == ["true", "false"]
    assert all("[x]" not in str(c) and "[ ]" not in str(c) for c in commands)


def test_table_reuses_first_paragraph_and_appends_rest():
    source = doc(
        {
            "type": "table",
            "content": [
                {
                    "type": "tableRow",
                    "content": [
                        {"type": "tableCell", "content": [p("一"), p("二")]},
                    ],
                }
            ],
        }
    )
    commands = compile_source(source)
    sets = [c for c in commands if c["command"] == "set" and "/tc[1]/p[1]" in c["path"]]
    adds = [
        c
        for c in commands
        if c["command"] == "add" and c.get("parent") == "/body/tbl[1]/tr[1]/tc[1]"
    ]
    assert len(sets) == 1  # 只有第一段格式；底纹作用于 tc 而非 tc/p。
    assert len(adds) == 1
    assert adds[0]["type"] == "paragraph"


def test_body_paragraph_index_ignores_table_cell_paragraphs():
    source = doc(
        {
            "type": "table",
            "content": [
                {
                    "type": "tableRow",
                    "content": [
                        {"type": "tableCell", "content": [p("一"), p("二")]},
                    ],
                }
            ],
        },
        p("表后正文"),
    )
    commands = compile_source(source)
    added = [
        c
        for c in commands
        if c["command"] == "add" and c.get("parent") == "/body" and c.get("type") == "paragraph"
    ]
    assert len(added) == 1
    assert not any(c.get("path") == "/body/p[2]" for c in commands)
    assert any(
        c["command"] == "add"
        and c.get("parent") == "/body/p[1]"
        and c.get("props", {}).get("text") == "表后正文"
        for c in commands
    )


def test_nested_list_is_written_inside_item_order_with_level():
    source = doc(
        {
            "type": "orderedList",
            "content": [
                {
                    "type": "listItem",
                    "content": [
                        p("父项"),
                        {
                            "type": "bulletList",
                            "content": [
                                {"type": "listItem", "content": [p("子项")]},
                            ],
                        },
                    ],
                }
            ],
        }
    )
    commands = compile_source(source)
    sets = [
        c
        for c in commands
        if c["command"] == "set"
        and c["path"] in ("/body/p[1]", "/body/p[2]")
        and "numId" in c["props"]
    ]
    assert [c["props"]["numLevel"] for c in sets] == [0, 1]
    assert sets[0]["props"]["numId"] != sets[1]["props"]["numId"]


def test_list_item_content_order_is_preserved():
    source = doc(
        {
            "type": "orderedList",
            "content": [
                {
                    "type": "listItem",
                    "content": [
                        p("第一段"),
                        {
                            "type": "bulletList",
                            "content": [
                                {"type": "listItem", "content": [p("子列表")]},
                            ],
                        },
                        p("第二段"),
                    ],
                }
            ],
        }
    )
    commands = compile_source(source)
    body_sets = [
        c
        for c in commands
        if c["command"] == "set" and c["path"] in ("/body/p[1]", "/body/p[2]", "/body/p[3]")
    ]
    assert [c["path"] for c in body_sets] == ["/body/p[1]", "/body/p[2]", "/body/p[3]"]
    assert [c["props"].get("numLevel") for c in body_sets] == [0, 1, None]
    assert "numId" not in body_sets[2]["props"]


def test_explicit_left_alignment_is_not_erased():
    commands = compile_source(doc(p("左对齐", textAlign="left")))
    paragraph = next(c for c in commands if c["command"] == "set" and c["path"] == "/body/p[1]")
    assert paragraph["props"]["align"] == "left"


def test_highlight_color_is_not_silently_replaced_with_yellow():
    source = doc(
        {
            "type": "paragraph",
            "content": [
                {
                    "type": "text",
                    "text": "高亮",
                    "marks": [
                        {
                            "type": "highlight",
                            "attrs": {"color": "var(--tt-color-highlight-green)"},
                        },
                    ],
                },
            ],
        }
    )
    commands = compile_source(source)
    run = next(c for c in commands if c.get("type") == "run")
    assert run["props"]["fill"] == "DCFCE7"


def test_only_explicit_header_cells_are_marked():
    source = doc(
        {
            "type": "table",
            "content": [
                {"type": "tableRow", "content": [{"type": "tableCell", "content": [p("数据")]}]},
                {"type": "tableRow", "content": [{"type": "tableHeader", "content": [p("表头")]}]},
            ],
        }
    )
    commands = compile_source(source)
    header_sets = [c for c in commands if c["command"] == "set" and c["props"].get("header")]
    assert [c["path"] for c in header_sets] == ["/body/tbl[1]/tr[2]"]
