"""结构化 Office 交付的会话 job 目录与链接安全检查。"""

from __future__ import annotations

import os
from pathlib import Path

from prismclaw.engine.toolkit.file.workspace import (
    assert_no_path_symlink,
)
from prismclaw.schema.shared.exceptions import WorkspaceBoundaryError


def prepare_delivery_dirs(
    workspace: Path, session_root: Path, job_id: str, *, tool_name: str
) -> tuple[Path, Path]:
    """在创建 job 前验证当前会话交付父目录及其词法链接。"""
    workspace_abs = Path(os.path.abspath(workspace))
    session_abs = Path(os.path.abspath(session_root))
    try:
        session_rel = session_abs.relative_to(workspace_abs)
    except ValueError as exc:
        raise WorkspaceBoundaryError("提交目录不在当前工作区内。") from exc
    try:
        for directory in (session_rel / "tool_results", session_rel / "outbox"):
            # 逐段拒绝符号链接；直接传 Path 在 Windows 上会被当成单段。
            assert_no_path_symlink(workspace, directory.as_posix())
            resolved = (workspace / directory).resolve()
            resolved.relative_to(session_abs.resolve())
        for directory in (
            session_rel / "tool_results" / job_id,
            session_rel / "outbox" / job_id,
        ):
            candidate = workspace / directory
            if candidate.is_symlink() or candidate.exists():
                raise WorkspaceBoundaryError(f"job 目录已存在：{directory}")
    except WorkspaceBoundaryError as exc:
        raise WorkspaceBoundaryError(f"{tool_name}：交付目录不安全：{exc}") from exc
    except (ValueError, OSError) as exc:
        raise WorkspaceBoundaryError(f"{tool_name}：交付目录不安全：{exc}") from exc
    return (
        session_abs / "tool_results" / job_id,
        session_abs / "outbox" / job_id,
    )


__all__ = ["prepare_delivery_dirs"]
