"""PrismDoc 门控契约：workspace/tooling 段按 `document.patch` 工具面切换文稿通道。

锁定三态门控（document.patch 在/不在工具面 × 文稿通道行）：
- workspace 段标题两形态，按工具面二选一（互斥，同输入只出其一）；
- 「唯一通道是 `document.patch`」只在工具在面时出现；
- 替代句「本模式未提供 `document.patch`」只在工具不在面时出现，
  且「需要另一份文稿」独立条此时不输出（语义已并入替代句）；
- `.pdoc.export` 导出条两态恒在；
- tooling 段的「文稿通道」禁令行要求 document.patch 与被禁通道
  （write/edit/bash）同时在面，否则不输出；
- 写门禁（_registered_pdoc_write_reason）纠正理由按工具面分支：
  不在面时不得把模型指向不存在的通道（死锁），两态共有 docId/baseRevision 前缀。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from prismclaw.engine.execution.loop.tools import _registered_pdoc_write_reason
from prismclaw.engine.execution.request._prompt_types import PromptInputs
from prismclaw.engine.execution.request.system_prompt import tooling_section, workspace_section


def _inputs(tools: list[tuple[str, str]]) -> PromptInputs:
    return PromptInputs(
        session_id="sess-123",
        workspace_id="ws-456",
        agent_id="agent-1",
        identity="你是 PrismClaw。",
        tools=tools,
        workspace_path="/tmp/ws",
    )


_WITH_PATCH = [("document.patch", "d"), ("read", "d"), ("write", "d"), ("bash", "d")]
_WITHOUT_PATCH = [("read", "d"), ("write", "d"), ("bash", "d")]
_EXPORT_LINE = "- 仅当用户明确要求 Word / PDF 时，才写 `outbox/<标题>.pdoc.export`；"
_NEW_DOC_LINE = "- 需要另一份文稿时用新标题新建，不在同一份上叠加互不相关的主题。"
_FALLBACK_LINE = (
    "- 本模式未提供 `document.patch`：不修改已登记的 PrismDoc；"
    "需要另一份文稿时用新标题新建，不在同一份上叠加互不相关的主题。"
)


def test_workspace_channel_rendered_when_document_patch_present() -> None:
    text = workspace_section(_inputs(_WITH_PATCH))
    assert text is not None
    assert "#### 排版（同时适用于首轮 Markdown 与 `document.patch` 片段）" in text
    assert "唯一通道是 `document.patch`" in text
    assert _NEW_DOC_LINE in text
    assert _FALLBACK_LINE not in text
    assert _EXPORT_LINE in text


def test_workspace_fallback_when_document_patch_absent() -> None:
    text = workspace_section(_inputs(_WITHOUT_PATCH))
    assert text is not None
    assert "#### 排版（同时适用于首轮 Markdown 与文稿修改片段）" in text
    assert _FALLBACK_LINE in text
    assert "唯一通道是 `document.patch`" not in text
    # 「需要另一份文稿」原条不输出：语义在替代句里，避免同义重复
    assert _NEW_DOC_LINE not in text
    assert _EXPORT_LINE in text


def test_workspace_export_line_present_in_both_tool_faces() -> None:
    for tools in (_WITH_PATCH, _WITHOUT_PATCH):
        text = workspace_section(_inputs(tools))
        assert text is not None
        assert _EXPORT_LINE in text
        assert "内容只能是 `docx` 或 `pdf` 一行" in text


@pytest.mark.parametrize(
    ("tools", "expect_channel_line"),
    [
        ([("document.patch", "d"), ("write", "d")], True),
        ([("document.patch", "d"), ("edit", "d")], True),
        ([("document.patch", "d"), ("bash", "d")], True),
        # patch 在面但无被禁通道：禁令无对象，不输出
        ([("document.patch", "d"), ("read", "d")], False),
        # patch 不在面：不得指一条本部署不存在的通道
        ([("write", "d"), ("edit", "d"), ("bash", "d")], False),
    ],
)
def test_tooling_doc_channel_line_gated_on_patch_and_write_channels(
    tools: list[tuple[str, str]],
    expect_channel_line: bool,
) -> None:
    text = tooling_section(_inputs(tools))
    assert text is not None
    assert ("**文稿通道**" in text) is expect_channel_line
    if expect_channel_line:
        assert "已登记的 PrismDoc 只能用 `document.patch` 修改" in text


_TITLE_WITH_PATCH = "#### 排版（同时适用于首轮 Markdown 与 `document.patch` 片段）"
_TITLE_WITHOUT_PATCH = "#### 排版（同时适用于首轮 Markdown 与文稿修改片段）"


def test_typography_headings_are_mutually_exclusive_per_tool_face() -> None:
    """「#### 排版…」两形态互斥：同一输入下恰好出现其一，不得同现或双缺。"""
    for tools, expected, other in (
        (_WITH_PATCH, _TITLE_WITH_PATCH, _TITLE_WITHOUT_PATCH),
        (_WITHOUT_PATCH, _TITLE_WITHOUT_PATCH, _TITLE_WITH_PATCH),
    ):
        text = workspace_section(_inputs(tools))
        assert text is not None
        assert text.count("#### 排版") == 1
        assert expected in text
        assert other not in text


# ---------------------------------------------------------------------------
# 写门禁死锁覆盖（§1.5）：纠正理由按工具面分支，不得指向不存在的通道
# ---------------------------------------------------------------------------


class _FakeTool:
    name = "document.patch"


class _FakeRegistry:
    def get(self, name: str) -> _FakeTool | None:
        return _FakeTool() if name == "document.patch" else None


def _register_pdoc(tmp_path: Any, ws_name: str) -> tuple[Any, SimpleNamespace]:
    """在独立工作区造已登记 PrismDoc，返回 (workspace, 最小 request)"""
    """（口径同 test_pdoc_write_gate）。"""
    from prismclaw.engine.document import create_document
    from prismclaw.engine.document.markdown import markdown_to_nodes
    from prismclaw.infra.workspace_paths import DOCUMENTS_DIR_NAME, ensure_session_layout

    workspace = tmp_path / ws_name
    session_id = "s1"
    session_root = ensure_session_layout(workspace, session_id)
    docs_root = session_root / DOCUMENTS_DIR_NAME
    content, _ = markdown_to_nodes("# 标题\n\n正文")
    create_document(
        docs_root,
        session_id=session_id,
        owner_user_id="u1",
        workspace_id="w1",
        title="报告",
        message_id="m1",
        content=content,
        source_path="报告.pdoc",
    )
    request = SimpleNamespace(session_id=session_id, user_id="u1")
    return workspace, request


def _rt_with_surface(
    workspace: Any, request: SimpleNamespace, callable_tools: set[str]
) -> SimpleNamespace:
    return SimpleNamespace(
        request=request,
        tool_workspace_path=workspace,
        deps=SimpleNamespace(tools=_FakeRegistry()),
        tool_ctx=SimpleNamespace(callable_tools=frozenset(callable_tools)),
    )


def test_pdoc_write_reason_points_to_patch_only_when_patch_in_surface(
    tmp_path: Any,
) -> None:
    """document.patch 在面：理由指向 `document.patch`；不在面：不得指不存在的通道。"""
    workspace, request = _register_pdoc(tmp_path, "ws-in")
    rt_in = _rt_with_surface(
        workspace, request, {"document.patch", "read", "write", "edit", "bash"}
    )
    reason_in = _registered_pdoc_write_reason(rt_in, "write", {"file_path": "outbox/报告.pdoc"})
    assert reason_in is not None
    assert "请改用 document.patch" in reason_in
    assert "本模式未提供" not in reason_in

    # 专家受限工具面：注册表里有 document.patch，但本模式不在可执行面（真机制）
    workspace2, request2 = _register_pdoc(tmp_path, "ws-out")
    rt_out = _rt_with_surface(workspace2, request2, {"read", "write", "edit", "bash"})
    reason_out = _registered_pdoc_write_reason(rt_out, "write", {"file_path": "outbox/报告.pdoc"})
    assert reason_out is not None
    assert "请改用 document.patch" not in reason_out
    assert "本模式未提供" in reason_out

    # 两态共有的登记前缀不变
    for reason in (reason_in, reason_out):
        assert "docId=" in reason and "baseRevision=" in reason


def test_pdoc_write_reason_without_deps_defaults_to_no_patch_hint(tmp_path: Any) -> None:
    """rt 不带 deps（纯夹具）保守判否：走「本模式未提供」分支，不指不存在的通道。"""
    workspace, request = _register_pdoc(tmp_path, "ws-plain")
    rt = SimpleNamespace(request=request, tool_workspace_path=workspace)
    reason = _registered_pdoc_write_reason(rt, "write", {"file_path": "outbox/报告.pdoc"})
    assert reason is not None
    assert "请改用 document.patch" not in reason
    assert "本模式未提供" in reason
