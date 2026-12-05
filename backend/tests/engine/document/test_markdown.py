"""Markdown ⇄ JSONContent 白名单映射的回归（P1-04 / §5）。

覆盖工具栏新增能力：行内高亮、任务列表（含与无序列表混排）、对齐降级记账。
"""
from prismclaw.engine.document.export.ooxml import _detect_degraded, _strip_unsupported_inline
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


def test_text_align_is_reported_as_degraded():
    centered = {
        "type": "doc",
        "content": [{
            "type": "paragraph",
            "attrs": {"textAlign": "center"},
            "content": [{"type": "text", "text": "居中"}],
        }],
    }
    assert "textAlign" in _detect_degraded(centered)
    left = {
        "type": "doc",
        "content": [{"type": "paragraph", "attrs": {"textAlign": "left"}, "content": []}],
    }
    assert "textAlign" not in _detect_degraded(left)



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
        "content": [{
            "type": "paragraph",
            "content": [{"type": "text", "text": "粗删",
                         "marks": [{"type": "bold"}, {"type": "strike"}]}],
        }],
    }
    assert doc_to_markdown(doc).strip() == "**~~粗删~~**"


def test_highlight_and_underline_are_reported_as_degraded():
    doc = {
        "type": "doc",
        "content": [{
            "type": "paragraph",
            "content": [
                {"type": "text", "text": "高亮", "marks": [{"type": "highlight"}]},
                {"type": "text", "text": "下划线", "marks": [{"type": "underline"}]},
            ],
        }],
    }
    assert set(_detect_degraded(doc)) == {"highlight", "underline"}


def test_unsupported_inline_is_stripped_for_export_only():
    md = "A ==高亮== B"
    assert _strip_unsupported_inline(md) == "A 高亮 B"
    # doc_to_markdown 保留语义标记供 <document-context> 使用，只导出链降级。
    doc, _ = markdown_to_nodes(md)
    assert "==高亮==" in doc_to_markdown(doc)
