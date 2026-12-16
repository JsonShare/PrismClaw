"""Markdown ⇄ JSONContent 白名单映射；仅供上下文/引用/生产派生使用。"""

from prismclaw.engine.document.markdown import doc_to_markdown, markdown_to_nodes


def test_inline_highlight_roundtrip():
    doc, degraded = markdown_to_nodes("这是==高亮==与**加粗**、`行内代码`、*斜体*。")
    assert degraded == []
    para = doc["content"][0]
    marks = [m["type"] for t in para["content"] for m in t.get("marks", [])]
    assert "highlight" in marks
    out = doc_to_markdown(doc)
    for token in ("==高亮==", "**加粗**", "`行内代码`", "*斜体*"):
        assert token in out


def test_task_list_roundtrip():
    doc, _ = markdown_to_nodes("- [ ] 待办事项\n- [x] 已完成事项\n")
    block = doc["content"][0]
    assert block["type"] == "taskList"
    assert [i["attrs"]["checked"] for i in block["content"]] == [False, True]
    out = doc_to_markdown(doc)
    assert "- [ ] 待办事项" in out
    assert "- [x] 已完成事项" in out


def test_mixed_list_splits_into_sibling_blocks():
    doc, _ = markdown_to_nodes("- 无序项\n- [ ] 待办事项\n")
    assert [n["type"] for n in doc["content"]] == ["bulletList", "taskList"]
    out = doc_to_markdown(doc)
    assert "- 无序项" in out
    assert "- [ ] 待办事项" in out


def test_ordered_list_exports_as_chinese_legal_numbering():
    doc, _ = markdown_to_nodes("1. 第一项\n2. 第二项\n10. 第十项\n")
    out = doc_to_markdown(doc)
    assert "一、第一项" in out
    assert "二、第二项" in out
    assert "十、第十项" in out
    assert "1. 第一项" not in out


def test_strike_roundtrip():
    doc, degraded = markdown_to_nodes("前 ~~删除线~~ 后")
    assert degraded == []
    marks = [m["type"] for t in doc["content"][0]["content"] for m in t.get("marks", [])]
    assert "strike" in marks
    assert "~~删除线~~" in doc_to_markdown(doc)


def test_strike_wraps_inside_bold_for_officecli():
    # officecli 实测 **~~text~~** 同时产出 w:b 与 w:strike，内层先包裹不能反。
    doc = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {
                        "type": "text",
                        "text": "粗删",
                        "marks": [{"type": "bold"}, {"type": "strike"}],
                    }
                ],
            }
        ],
    }
    assert doc_to_markdown(doc).strip() == "**~~粗删~~**"


def _inline_types(doc):
    return [n["type"] for n in doc["content"][0]["content"]]


def test_br_tag_becomes_hard_break_not_literal_text():
    """<br> 必须变成 hardBreak；字面 "<br>" 出现在正文就是导出后的可见垃圾。"""
    doc, degraded = markdown_to_nodes("第一行<br>第二行")
    assert degraded == []
    assert _inline_types(doc) == ["text", "hardBreak", "text"]
    assert all("<br" not in n.get("text", "") for n in doc["content"][0]["content"])


def test_br_tag_variants_all_hard_break():
    for token in ("<br>", "<br/>", "<br />", "<BR>", "</br>"):
        doc, degraded = markdown_to_nodes(f"甲{token}乙")
        assert degraded == [], token
        assert _inline_types(doc) == ["text", "hardBreak", "text"], token


def test_br_alone_on_line_leaves_single_break_paragraph():
    """落款处的孤立 <br> 行：留一个只含换行的空段落，不产出字面标签。"""
    doc, degraded = markdown_to_nodes("此致\n\n<br>\n\n申请执行人：王琦")
    assert degraded == []
    assert [n["type"] for n in doc["content"]] == ["paragraph"] * 3
    assert doc["content"][1]["content"] == [{"type": "hardBreak"}]
    assert doc["content"][2]["content"][0]["text"] == "申请执行人：王琦"


def test_other_html_tags_stripped_but_text_kept():
    doc, degraded = markdown_to_nodes('<span style="color:red">重要</span>提示')
    assert doc["content"][0]["content"][0]["text"] == "重要提示"
    assert degraded == ['<span style="color:red">重要</span>提示']


def test_tag_only_line_produces_no_block():
    doc, degraded = markdown_to_nodes("正文\n\n</div>\n\n<!-- 注释 -->\n\n尾部")
    assert [n["content"][0]["text"] for n in doc["content"]] == ["正文", "尾部"]
    assert len(degraded) == 2


def test_html_inside_code_is_untouched():
    inline, _ = markdown_to_nodes("用法：`<br>` 表示换行")
    assert inline["content"][0]["content"][1]["text"] == "<br>"

    fenced, degraded = markdown_to_nodes("```html\n<div>x</div>\n```")
    assert degraded == []
    assert fenced["content"][0]["content"][0]["text"] == "<div>x</div>"


def test_angle_bracket_comparison_not_treated_as_tag():
    doc, degraded = markdown_to_nodes("要求 a < b 且 1<2 成立")
    assert degraded == []
    assert doc["content"][0]["content"][0]["text"] == "要求 a < b 且 1<2 成立"


def test_hard_break_roundtrips_to_single_newline():
    doc, _ = markdown_to_nodes("第一行<br>第二行")
    assert doc_to_markdown(doc) == "第一行\n第二行\n"


def test_break_only_paragraph_dropped_from_markdown_view():
    """回写给 AI 的文稿视图不保留纯换行段落，避免堆出连续空行。"""
    doc, _ = markdown_to_nodes("甲\n\n<br>\n\n乙")
    assert doc_to_markdown(doc) == "甲\n\n乙\n"
