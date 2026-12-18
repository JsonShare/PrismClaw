"""V2 §8.2：已登记 .pdoc 的结构化写入必须被工具门硬拦。"""

from __future__ import annotations

from types import SimpleNamespace

from prismclaw.engine.document import create_document
from prismclaw.engine.document.markdown import markdown_to_nodes
from prismclaw.engine.execution.loop.tools import _registered_pdoc_write_reason
from prismclaw.infra.workspace_paths import DOCUMENTS_DIR_NAME, ensure_session_layout


def _runtime(tmp_path):
    workspace = tmp_path / "ws"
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
    rt = SimpleNamespace(
        request=SimpleNamespace(session_id=session_id, user_id="u1"),
        tool_workspace_path=workspace,
    )
    return rt


def test_registered_pdoc_write_is_blocked_with_guidance(tmp_path):
    rt = _runtime(tmp_path)
    reason = _registered_pdoc_write_reason(rt, "write", {"file_path": "outbox/报告.pdoc"})
    assert reason is not None
    assert "document.patch" in reason
    assert "docId=" in reason and "baseRevision=" in reason


def test_edit_and_other_paths(tmp_path):
    rt = _runtime(tmp_path)
    assert _registered_pdoc_write_reason(rt, "edit", {"file_path": "outbox/报告.pdoc"}) is not None
    assert _registered_pdoc_write_reason(rt, "write", {"file_path": "outbox/其他.pdoc"}) is None
    assert _registered_pdoc_write_reason(rt, "read", {"file_path": "outbox/报告.pdoc"}) is None
    assert _registered_pdoc_write_reason(rt, "write", {"file_path": "project/报告.pdoc"}) is None
    # 路径口径与 write/edit 工具一致：格式泄漏、会话自引用与 outbox 内 .. 都归一。
    assert (
        _registered_pdoc_write_reason(rt, "write", {"file_path": '"outbox/报告.pdoc"'}) is not None
    )
    assert (
        _registered_pdoc_write_reason(rt, "write", {"file_path": "sessions/s1/outbox/报告.pdoc"})
        is not None
    )
    assert (
        _registered_pdoc_write_reason(rt, "write", {"file_path": "outbox/sub/../报告.pdoc"})
        is not None
    )
    # 裸文件名写入会被文件工具本身拒绝（缺虚拟前缀），门不必误拦。
    assert _registered_pdoc_write_reason(rt, "write", {"file_path": "报告.pdoc"}) is None
    assert _registered_pdoc_write_reason(rt, "write", {"file_path": "outbox/../报告.pdoc"}) is None


def test_physical_session_dir_name_is_recognized(tmp_path):
    """语义 session_id 的落盘名由 ``session_dir_name`` 派生；present_files 回显的正是物理名。

    门若拿语义 id 比较目录段，模型照抄回显路径即可绕过（本用例钉住该回归）。
    """
    workspace = tmp_path / "ws"
    semantic_id = "web:admin:default:s:abc123"
    session_root = ensure_session_layout(workspace, semantic_id)
    content, _ = markdown_to_nodes("# 标题\n\n正文")
    create_document(
        session_root / DOCUMENTS_DIR_NAME,
        session_id=semantic_id,
        owner_user_id="u1",
        workspace_id="w1",
        title="报告",
        message_id="m1",
        content=content,
        source_path="报告.pdoc",
    )
    rt = SimpleNamespace(
        request=SimpleNamespace(session_id=semantic_id, user_id="u1"),
        tool_workspace_path=workspace,
    )
    assert session_root.name != semantic_id
    assert (
        _registered_pdoc_write_reason(
            rt, "write", {"file_path": f"sessions/{session_root.name}/outbox/报告.pdoc"}
        )
        is not None
    )
