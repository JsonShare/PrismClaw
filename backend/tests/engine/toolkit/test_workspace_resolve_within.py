"""通道 A（虚拟路径契约）回归测试。

锁定三条验收不变量：
  1. 字面 shell 变量（``$PRISMCLAW_OUTBOX_DIR/x``）进文件工具必须报错，不能
     生成名为 ``$...`` 的目录；
  2. 容器挂载点前缀泄漏（``/workspace/...``）按设计剥离；
  3. 裸路径写必须显式前缀（``outbox/`` / ``tool_results/`` / ``project/``），
     无兜底猜测。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from prismclaw.engine.toolkit.file.workspace import (
    WorkspaceResolver,
)
from prismclaw.schema.config.config import WorkspaceConfig
from prismclaw.schema.shared.exceptions import WorkspaceBoundaryError


def _resolver() -> WorkspaceResolver:
    return WorkspaceResolver(WorkspaceConfig())


def test_literal_shell_variable_is_rejected(tmp_path: Path):
    with pytest.raises(WorkspaceBoundaryError, match="shell 变量"):
        _resolver().resolve_within(tmp_path, "$PRISMCLAW_OUTBOX_DIR/report.md", for_write=True)

    # 且不能留下字面 `$` 目录
    assert not (tmp_path / "$PRISMCLAW_OUTBOX_DIR").exists()


def test_container_workspace_prefix_is_stripped(tmp_path: Path):
    resolved = _resolver().resolve_within(tmp_path, "workspace/notes/a.md")

    assert resolved == (tmp_path / "notes" / "a.md").resolve()


def _mk_session(tmp_path: Path, sid: str = "s1") -> Path:
    session_root = tmp_path / "sessions" / sid
    (session_root / "outbox").mkdir(parents=True)
    return session_root


def test_sessions_prefix_same_session_normalizes_no_double_nesting(tmp_path: Path):
    """`sessions/<sid>/outbox/x`（present_files 报错/系统提示里的物理格式，
    模型照抄）本会话自引用时必须归一，不得拼出
    ``outbox/sessions/<sid>/outbox/x`` 双重嵌套——包括文件尚不存在的写场景。
    """
    sr = _mk_session(tmp_path)
    existing = sr / "outbox" / "report.docx"
    existing.write_text("x", encoding="utf-8")

    r = _resolver()
    assert r.resolve_within(tmp_path, "sessions/s1/outbox/report.docx", session_root=sr) == existing
    # 写新文件：落点必须是 session outbox/ 根下，而非 outbox/sessions/... 嵌套
    assert (
        r.resolve_within(tmp_path, "sessions/s1/outbox/new.docx", session_root=sr, for_write=True)
        == sr / "outbox" / "new.docx"
    )
    # 读不存在文件：报错路径同样不嵌套
    assert (
        r.resolve_within(tmp_path, "sessions/s1/outbox/missing.docx", session_root=sr)
        == sr / "outbox" / "missing.docx"
    )


def test_sessions_prefix_cross_session_is_read_only(tmp_path: Path):
    sr = _mk_session(tmp_path, "s1")
    other = tmp_path / "sessions" / "s2" / "outbox" / "o.docx"
    other.parent.mkdir(parents=True)
    other.write_text("y", encoding="utf-8")

    r = _resolver()
    # 跨会话读：直达 workspace 根下目标会话目录
    assert r.resolve_within(tmp_path, "sessions/s2/outbox/o.docx", session_root=sr) == other
    # 跨会话写：拒绝
    with pytest.raises(WorkspaceBoundaryError, match="禁止写入"):
        r.resolve_within(tmp_path, "sessions/s2/outbox/evil.docx", session_root=sr, for_write=True)


def test_encoded_subagent_outbox_is_readable_from_parent_but_not_writable(
    tmp_path: Path,
) -> None:
    from prismclaw.infra.workspace_paths import session_dir_name

    parent = _mk_session(tmp_path, "parent-dir")
    child_sid = "web:admin:default:s:parent#sub:abc"
    child_dir = tmp_path / "sessions" / session_dir_name(child_sid)
    artifact = child_dir / "outbox" / "H1.md"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("evidence matrix", encoding="utf-8")

    tool_path = f"sessions/{session_dir_name(child_sid)}/outbox/H1.md"
    resolver = _resolver()
    assert resolver.resolve_within(tmp_path, tool_path, session_root=parent) == artifact
    with pytest.raises(WorkspaceBoundaryError, match="禁止写入"):
        resolver.resolve_within(tmp_path, tool_path, session_root=parent, for_write=True)


def test_absolute_cross_session_write_is_rejected(tmp_path: Path):
    sr = _mk_session(tmp_path, "s1")
    other = tmp_path / "sessions" / "s2" / "inbox" / "source.docx"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"source")

    with pytest.raises(WorkspaceBoundaryError, match="其他会话"):
        _resolver().resolve_within(tmp_path, str(other), session_root=sr, for_write=True)


def test_root_refs_are_read_only_and_never_map_to_outbox(tmp_path: Path):
    sr = _mk_session(tmp_path)
    source = tmp_path / ".refs" / "source.md"
    source.parent.mkdir()
    source.write_text("source", encoding="utf-8")

    resolver = _resolver()
    assert resolver.resolve_within(tmp_path, ".refs/source.md", session_root=sr) == source.resolve()
    for raw in (".refs/new.md", "project/.refs/new.md"):
        with pytest.raises(WorkspaceBoundaryError, match="禁止写入"):
            resolver.resolve_within(tmp_path, raw, session_root=sr, for_write=True)


@pytest.mark.parametrize(
    "raw",
    [
        "project/x/../sessions/s2/inbox/pwned.txt",
        "project/x/../.refs/pwned-refs.txt",
        "project/x/../.work/cache/pwned.json",
        "project/x/../biz_domain/pwned.txt",
    ],
)
def test_normalized_write_target_cannot_escape_project_policy(tmp_path: Path, raw: str) -> None:
    sr = _mk_session(tmp_path)
    with pytest.raises(WorkspaceBoundaryError, match="禁止写入"):
        _resolver().resolve_within(tmp_path, raw, session_root=sr, for_write=True)


# ── 写禁令段比较 casefold（G 终审安全面）────────────────────────────────
# APFS/Windows 大小写不敏感文件系统上 `Sessions`≡`sessions`：大小写变体必须
# 同样命中禁令，否则 `project/Sessions/<其他sid>/x` 可写进真实 sessions 树
# （跨会话写绕过）。


@pytest.mark.parametrize(
    "raw",
    [
        "project/Sessions/x",
        "project/.Work/x",
        "project/BIZ_DOMAIN/x",
        "project/.Refs/x",
    ],
)
def test_write_forbidden_segments_case_variants_rejected(tmp_path: Path, raw: str) -> None:
    sr = _mk_session(tmp_path)
    with pytest.raises(WorkspaceBoundaryError, match="禁止写入"):
        _resolver().resolve_within(tmp_path, raw, session_root=sr, for_write=True)


def test_write_forbidden_segments_lowercase_still_enforced(tmp_path: Path) -> None:
    """小写正例不回退：小写禁令照拒，普通 project/ 写照常。"""
    sr = _mk_session(tmp_path)
    r = _resolver()
    with pytest.raises(WorkspaceBoundaryError, match="禁止写入"):
        r.resolve_within(
            tmp_path, "project/sessions/s2/inbox/x.txt", session_root=sr, for_write=True
        )
    assert r.resolve_within(tmp_path, "project/docs/a.txt", session_root=sr, for_write=True) == (
        tmp_path / "docs" / "a.txt"
    ).resolve()


def test_write_target_validation_casefold_blocks_absolute_variant(tmp_path: Path) -> None:
    """最终写策略 chokepoint（_validate_write_target）同样按 casefold 拦截：
    大小写变体的绝对路径不得绕过跨会话写禁令。"""
    sr = _mk_session(tmp_path, "s1")
    other = tmp_path / "Sessions" / "s2" / "inbox" / "pwn.txt"
    with pytest.raises(WorkspaceBoundaryError, match="禁止写入"):
        _resolver().resolve_within(tmp_path, str(other), session_root=sr, for_write=True)


# ── G5：工作台元数据文件写禁令（workbench-data.json，跨域通用信封约定） ──


def test_workbench_meta_write_at_project_root_rejected(tmp_path: Path) -> None:
    """根级元数据文件禁写（_validate_write_target 是所有文件工具写路径 chokepoint）。"""
    with pytest.raises(WorkspaceBoundaryError, match="元数据"):
        _resolver().resolve_within(tmp_path, "project/workbench-data.json", for_write=True)
    assert not (tmp_path / "workbench-data.json").exists()


def test_workbench_meta_read_at_project_root_allowed(tmp_path: Path) -> None:
    """read 不设禁令：模型可读元数据文件。"""
    meta = tmp_path / "workbench-data.json"
    meta.write_text("{}", encoding="utf-8")
    assert _resolver().resolve_within(tmp_path, "project/workbench-data.json") == meta.resolve()


def test_workbench_meta_in_subdir_writable(tmp_path: Path) -> None:
    """子目录同名文件是普通用户文件，不拦（只保护工作区根那一份）。"""
    assert _resolver().resolve_within(
        tmp_path, "project/docs/workbench-data.json", for_write=True
    ) == (tmp_path / "docs" / "workbench-data.json").resolve()


def test_workbench_meta_write_case_variant_rejected(tmp_path: Path) -> None:
    """段名比较统一 casefold：大小写变体同样命中禁令。"""
    with pytest.raises(WorkspaceBoundaryError):
        _resolver().resolve_within(tmp_path, "project/WorkBench-Data.JSON", for_write=True)


def test_workbench_meta_shadow_dir_write_rejected(tmp_path: Path) -> None:
    """写 workbench-data.json/<sub> 会在根建同名目录坑死元数据文件 → 一并拒绝。"""
    with pytest.raises(WorkspaceBoundaryError):
        _resolver().resolve_within(
            tmp_path, "project/workbench-data.json/sub/x.md", for_write=True
        )
    assert not (tmp_path / "workbench-data.json").exists()


def test_symlink_check_accepts_relative_workspace_path(tmp_path: Path, monkeypatch) -> None:
    from prismclaw.engine.toolkit.file.workspace import assert_no_path_symlink

    source = tmp_path / "s1" / "inbox" / "a.md"
    source.parent.mkdir(parents=True)
    source.write_text("a", encoding="utf-8")
    monkeypatch.chdir(tmp_path.parent)

    assert_no_path_symlink(Path(tmp_path.name), "s1/inbox/a.md")


def test_ensure_session_layout_creates_all_standard_subdirs(tmp_path: Path):
    """新会话必须在 run 启动时就建好全部标准子目录，读取方不应看到“不存在”。"""
    from prismclaw.infra.workspace_paths import SESSION_SUBDIRS, ensure_session_layout

    root = ensure_session_layout(tmp_path, "web:admin:default:s:1")

    assert root == tmp_path / "sessions" / "s-1"
    for sub in SESSION_SUBDIRS:
        assert (root / sub).is_dir(), sub
    # 幂等：重复调用不报错且落点不变
    assert ensure_session_layout(tmp_path, "web:admin:default:s:1") == root


def test_session_root_uses_resolved_workspace_without_user_id(tmp_path: Path) -> None:
    """已有 workspace_path 时，不应因 headless 请求缺少 user_id 而丢失 outbox。"""
    from prismclaw.engine.toolkit.builtin.file_helpers import session_root
    from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext

    semantic_sid = "web:headless:default:s:residual"
    context = ToolContext(
        workspace_id="commercial-team-workspace",
        workspace_path=tmp_path,
        session_id=semantic_sid,
        user_id=None,
    )

    root = session_root(context)
    assert root == tmp_path / "sessions" / "s-residual"
    (root / "outbox").mkdir(parents=True)

    target = _resolver().resolve_within(
        tmp_path,
        "outbox/case-reconstruction.json",
        session_root=root,
        for_write=True,
    )
    assert target == root / "outbox" / "case-reconstruction.json"


def test_session_root_without_session_id_is_none(tmp_path: Path) -> None:
    from prismclaw.engine.toolkit.builtin.file_helpers import session_root
    from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext

    context = ToolContext(workspace_id="ws", workspace_path=tmp_path)
    assert session_root(context) is None
