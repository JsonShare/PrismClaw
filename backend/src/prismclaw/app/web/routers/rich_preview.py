"""会话内文件的富预览取流（MarkdownRenderer 引用型围栏专用）。

前端把围栏里的 ``src`` 原样作为 ``path`` 传来，并附上 ``threadId`` /
``workspaceId``。这里只允许取该会话目录内的文件：虚拟路径语义复用引擎的
``WorkspaceResolver``，最终再收敛到会话子树，避免 ``project/``、跨会话
``sessions/<sid>/`` 或 ``.work/`` 系统区被富预览通道读到。
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web._routes_helpers import (
    _clean_workspace_id,
    _raw_text_media_type,
    _resolve_workspace_root,
)
from prismclaw.engine.toolkit.file.workspace import (
    WorkspaceBoundaryError,
    WorkspaceResolver,
    clean_rel_path,
    is_remote_url,
)
from prismclaw.infra.workspace_paths import normalize_session_rel_path, session_dir_in
from prismclaw.schema.config.config import WorkspaceConfig

rich_preview_router = APIRouter(tags=["rich-preview"])

_INVALID_PATH = "Invalid file path"
_HTML_CSP = "default-src 'none'; style-src 'unsafe-inline'"
# 会话内允许被富预览读取的子树（与 WorkspaceResolver._SESSION_PREFIXES 对齐，
# 但不含 .work/ 与 documents/ 等系统区）。
_ALLOWED_SUBDIRS = frozenset({"outbox", "inbox", "context_blocks", "tool_results"})
_ABSOLUTE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _resolve_session_preview_file(
    *, raw_path: str, thread_id: str, workspace_root: Path
) -> Path:
    """把 ``path`` 解析到本会话内的真实文件；越界/非法一律 403，缺失 404。"""
    raw = (raw_path or "").strip()
    # clean_rel_path 会剥掉 leading '/'，故绝对路径必须在清洗前拒绝；
    # 远程 URL（含 file://）同样在入口拒绝，绝不落盘拼接。
    if (
        not raw
        or raw.startswith(("/", "~"))
        or _ABSOLUTE_RE.match(raw)
        or is_remote_url(raw)
    ):
        raise HTTPException(status_code=403, detail=_INVALID_PATH)

    # 富预览的 src 来自围栏字面量，不需要相对跳转；任何 .. 段一律视为穿越。
    normalized = clean_rel_path(raw)
    if not normalized or ".." in normalized.split("/"):
        raise HTTPException(status_code=403, detail=_INVALID_PATH)
    # src 可能带语义 session id（sessions/web:.../outbox/...），落盘目录名
    # 的映射与 _resolve_workspace_path 共用同一权威规则。
    normalized = normalize_session_rel_path(normalized)

    try:
        session_dir = session_dir_in(workspace_root, thread_id).resolve()
    except (ValueError, OSError, RuntimeError):
        raise HTTPException(status_code=403, detail=_INVALID_PATH) from None

    # 虚拟路径前缀（outbox/、inbox/、sessions/<sid>/... 等）的唯一解析入口。
    # config 只供 WorkspaceResolver.resolve() 使用，resolve_within 不读它。
    resolver = WorkspaceResolver(
        WorkspaceConfig(workspaces={"default": str(workspace_root)})
    )
    try:
        target = resolver.resolve_within(
            workspace_root, normalized, session_root=session_dir
        )
    except (WorkspaceBoundaryError, ValueError, OSError, RuntimeError):
        raise HTTPException(status_code=403, detail=_INVALID_PATH) from None

    # resolve_within 还放行 project/（工作区根）与跨会话 sessions/<sid>/...，
    # 且 symlink 可能把允许子树指向会话系统区；这里统一收敛到本会话允许子树。
    for subdir in _ALLOWED_SUBDIRS:
        allowed_root = session_dir / subdir
        if target == allowed_root or allowed_root in target.parents:
            break
    else:
        raise HTTPException(status_code=403, detail=_INVALID_PATH)

    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return target


@rich_preview_router.get("/rich-preview")
async def get_rich_preview(
    request: Request,
    user_id: str = Depends(get_current_user),
    path: str = "",
    threadId: str = "",
    workspaceId: str = "default",
) -> Response:
    """按会话取富预览资源；响应头统一 nosniff，html 额外收紧 CSP。"""
    wid = _clean_workspace_id(workspaceId)
    workspace_root = _resolve_workspace_root(
        request=request, user_id=user_id, workspace_id=wid
    )
    target = _resolve_session_preview_file(
        raw_path=path, thread_id=threadId, workspace_root=workspace_root
    )

    media_type = _raw_text_media_type(str(target))
    headers = {"X-Content-Type-Options": "nosniff"}
    if media_type.split(";", 1)[0].strip().lower() == "text/html":
        headers["Content-Security-Policy"] = _HTML_CSP
    return FileResponse(
        path=str(target),
        media_type=media_type or "application/octet-stream",
        headers=headers,
    )
