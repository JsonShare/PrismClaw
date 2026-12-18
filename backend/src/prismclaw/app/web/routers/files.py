"""Files-related API routes (extracted from routes.py)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import shutil
import zipfile
from collections.abc import Iterator, Sequence
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from prismclaw.app.auth.auth import get_current_user, verify_jwt
from prismclaw.app.web._routes_helpers import (
    _candidate_file_targets,
    _clean_workspace_id,
    _content_disposition_attachment,
    _content_disposition_inline,
    _csp_for_mime,
    _raw_text_media_type,
    _resolve_workspace_path,
    _resolve_workspace_root,
)
from prismclaw.app.web.deps import get_web_deps
from prismclaw.infra.workspace_paths import (
    DOCUMENTS_DIR_NAME,
    WORKBENCH_META_FILENAME,
    clean_rel_path,
    is_workbench_meta_rel,
    resolve_workspace_dir,
)
from prismclaw.runtime.facade.toolkit import split_rel_path

# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class FileEntry(BaseModel):
    name: str
    path: str
    kind: str
    size_bytes: int | None = None
    mtime_ms: int | None = None


class ListFilesResponse(BaseModel):
    workspace_id: str
    path: str
    entries: list[FileEntry]
    offset: int = 0
    limit: int = 0
    has_more: bool = False


class FileTextResponse(BaseModel):
    path: str
    text: str
    truncated: bool = False


class SimpleOkResponse(BaseModel):
    ok: bool = True


class MkdirRequest(BaseModel):
    path: str


class WriteTextRequest(BaseModel):
    path: str
    content: str
    overwrite: bool = True


class DeleteRequest(BaseModel):
    path: str
    recursive: bool = False


class MoveRequest(BaseModel):
    src: str
    dst: str
    overwrite: bool = False


class SearchMatch(BaseModel):
    path: str
    kind: str


class SearchResponse(BaseModel):
    workspace_id: str
    query: str
    matches: list[SearchMatch]
    truncated: bool = False


class UploadItem(BaseModel):
    original_name: str
    path: str
    size_bytes: int
    mime_type: str | None = None


class SkippedItem(BaseModel):
    """A file the upload pipeline rejected, with a machine-readable ``code``.

    Codes (single source of truth in ``upload_paths`` / ``upload_pipeline``):
      ``blocked_type``    — extension is in the executable blocklist
      ``noise``           — OS metadata artifact (``.DS_Store`` / ``__MACOSX`` / …)
      ``disk_full``       — workspace cannot hold the file (sink pre-check)
      ``invalid_path``    — sanitized path escapes the destination root
      ``transfer_failed`` — chunk RPC failure / decode error / unexpected error
    """

    name: str
    code: str


class UploadResponse(BaseModel):
    files: list[UploadItem]
    skipped: list[SkippedItem] = []
    session_id: str | None = None  # 自动生成时返回（无 session_id 上传场景）


# ---------------------------------------------------------------------------
# Helper: extract user_id from request for download fallback
# ---------------------------------------------------------------------------


def _get_user_from_request(request: Request) -> str:
    """从 Authorization Bearer 或 _token 查询参数中提取 user_id（下载 fallback 兼容）。"""
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:]
        settings = get_web_deps(request).web_settings
        user_id = verify_jwt(token, settings.jwt_secret)
        if user_id is not None:
            return user_id

    raw_token = request.query_params.get("_token", "")
    if raw_token:
        settings = get_web_deps(request).web_settings
        user_id = verify_jwt(raw_token, settings.jwt_secret)
        if user_id is not None:
            return user_id

    raise HTTPException(status_code=401, detail="Missing or invalid token")


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

files_router = APIRouter(prefix="/files", tags=["files"])

# 目录项层级隐藏：沿用既有语义（只隐藏该目录项，不改变其内部可见性）。
_HIDDEN_DIR_NAMES = frozenset({".git", ".DS_Store", ".work", ".refs", DOCUMENTS_DIR_NAME})


def _is_document_store_path(path: Path, root: Path) -> bool:
    """PrismDoc 事件存储的整个子树不暴露给文件树。

    /files/list 用 iterdir、/files/search 用 rglob；只按 name 过滤会让
    深层遍历把 documents/<docId>/meta.json 等内部文件列出来。
    """
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    return DOCUMENTS_DIR_NAME in rel.parts


@files_router.get("/list", response_model=ListFilesResponse)
async def list_files(
    request: Request,
    user_id: str = Depends(get_current_user),
    workspace_id: str = "default",
    path: str = "",
    kind: str = "all",
    offset: int = 0,
    limit: int = 500,
    query: str | None = None,
) -> ListFilesResponse:
    wid = _clean_workspace_id(workspace_id)
    rel = (path or "").lstrip("/")
    if limit <= 0:
        limit = 500
    if limit > 5000:
        limit = 5000
    if offset < 0:
        offset = 0

    workspace_root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)
    target = _resolve_workspace_path(workspace_root, rel)
    if not target.exists():
        raise HTTPException(status_code=404, detail="Path not found")
    if not target.is_dir():
        raise HTTPException(status_code=400, detail="Path is not a directory")

    only_dirs = kind == "dirs"
    only_files = kind == "files"
    q = query.strip().lower() if isinstance(query, str) and query.strip() else None

    entries_all: list[FileEntry] = []
    try:
        for p in target.iterdir():
            name = p.name
            if name in _HIDDEN_DIR_NAMES or _is_document_store_path(p, workspace_root):
                continue
            if q and q not in name.lower():
                continue
            if only_dirs and not p.is_dir():
                continue
            if only_files and not p.is_file():
                continue
            try:
                st = p.stat()
            except OSError:
                st = None
            rel_path = str(p.relative_to(workspace_root.expanduser().resolve()))
            if p.is_dir():
                entries_all.append(
                    FileEntry(
                        name=name,
                        path=rel_path,
                        kind="dir",
                        mtime_ms=int(st.st_mtime * 1000) if st is not None else None,
                    )
                )
            elif p.is_file():
                entries_all.append(
                    FileEntry(
                        name=name,
                        path=rel_path,
                        kind="file",
                        size_bytes=int(st.st_size) if st is not None else None,
                        mtime_ms=int(st.st_mtime * 1000) if st is not None else None,
                    )
                )
    except OSError:
        raise HTTPException(status_code=500, detail="Failed to list directory") from None

    entries_all.sort(key=lambda e: (e.kind != "dir", (e.name or "").lower()))
    page = entries_all[offset : offset + limit]
    has_more = offset + limit < len(entries_all)
    return ListFilesResponse(
        workspace_id=wid,
        path=rel,
        entries=page,
        offset=offset,
        limit=limit,
        has_more=has_more,
    )


@files_router.get("/text", response_model=FileTextResponse)
async def get_file_text(
    request: Request,
    user_id: str = Depends(get_current_user),
    workspace_id: str = "default",
    path: str = "",
) -> FileTextResponse:
    wid = _clean_workspace_id(workspace_id)
    rel = (path or "").lstrip("/")
    workspace_root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)
    targets = _candidate_file_targets(workspace_root=workspace_root, raw_path=path)
    target = next((t for t in targets if t.exists() and t.is_file()), None)
    if target is None:
        tried = "; ".join(str(t) for t in targets) or "(no candidates)"
        raise HTTPException(
            status_code=404,
            detail=f"File not found (workspace_root={workspace_root}; tried: {tried})",
        )

    max_bytes = 200_000
    try:
        data = target.read_bytes()
    except OSError:
        raise HTTPException(status_code=500, detail="Failed to read file") from None

    truncated = False
    if len(data) > max_bytes:
        data = data[:max_bytes]
        truncated = True
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=415, detail="Not a UTF-8 text file") from None

    return FileTextResponse(path=rel, text=text, truncated=truncated)


@files_router.get("/raw")
async def get_file_raw(
    request: Request,
    user_id: str = Depends(get_current_user),
    workspace_id: str = "default",
    path: str = "",
) -> Response:
    wid = _clean_workspace_id(workspace_id)
    workspace_root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)
    targets = _candidate_file_targets(workspace_root=workspace_root, raw_path=path)
    target = next((t for t in targets if t.exists() and t.is_file()), None)
    if target is None:
        tried = "; ".join(str(t) for t in targets) or "(no candidates)"
        raise HTTPException(
            status_code=404,
            detail=f"File not found (workspace_root={workspace_root}; tried: {tried})",
        )

    try:
        size = target.stat().st_size
    except OSError:
        raise HTTPException(status_code=500, detail="Failed to stat file") from None
    if size > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="File too large to preview")

    media_type = _raw_text_media_type(str(target))
    csp = _csp_for_mime(media_type)
    headers = {"Content-Disposition": _content_disposition_inline(target.name)}
    if csp:
        headers["Content-Security-Policy"] = csp
    return FileResponse(
        path=str(target),
        media_type=media_type or "application/octet-stream",
        headers=headers,
    )


@files_router.get("/download")
async def download_file(
    request: Request,
    user_id: str = Depends(get_current_user),
    workspace_id: str = "default",
    path: str = "",
) -> Response:
    """Download a file with Content-Disposition: attachment."""
    wid = _clean_workspace_id(workspace_id)
    workspace_root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)
    targets = _candidate_file_targets(workspace_root=workspace_root, raw_path=path)
    target = next((t for t in targets if t.exists() and t.is_file()), None)
    if target is None:
        tried = "; ".join(str(t) for t in targets) or "(no candidates)"
        raise HTTPException(
            status_code=404,
            detail=f"File not found (workspace_root={workspace_root}; tried: {tried})",
        )

    media_type = _raw_text_media_type(str(target))
    return FileResponse(
        path=str(target),
        media_type=media_type or "application/octet-stream",
        headers={"Content-Disposition": _content_disposition_attachment(target.name)},
    )


@files_router.get("/office_preview")
async def get_office_preview_pdf(
    request: Request,
    user_id: str = Depends(get_current_user),
    workspace_id: str = "default",
    path: str = "",
) -> Response:
    wid = _clean_workspace_id(workspace_id)
    rel = (path or "").lstrip("/")
    ext = Path(rel).suffix.lower()
    if ext not in {".xlsx", ".xls", ".pptx", ".ppt", ".docx", ".doc"}:
        raise HTTPException(status_code=415, detail="Not a supported office file")

    workspace_root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)
    targets = _candidate_file_targets(workspace_root=workspace_root, raw_path=path)
    target = next((t for t in targets if t.exists() and t.is_file()), None)
    if target is None:
        tried = "; ".join(str(t) for t in targets) or "(no candidates)"
        raise HTTPException(
            status_code=404,
            detail=f"File not found (workspace_root={workspace_root}; tried: {tried})",
        )

    try:
        st = target.stat()
    except OSError:
        raise HTTPException(status_code=500, detail="Failed to stat file") from None
    if st.st_size > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="File too large to preview")

    from prismclaw.infra.workspace_paths import work_dir
    from prismclaw.lib.office.convert import ConvertError, convert

    preview_dir = work_dir(workspace_root, "cache", "previews")
    preview_dir.mkdir(parents=True, exist_ok=True)
    key_src = f"{target.resolve()}|{st.st_mtime_ns}|{st.st_size}".encode()
    key = hashlib.sha256(key_src).hexdigest()
    out_pdf = preview_dir / f"{key}.pdf"

    if not out_pdf.exists():
        # soffice 调用、60s 超时、临时目录清理统一收敛到 lib/office/convert.py，
        # 预览与 PrismDoc 导出共用，不保留第二份实现。
        try:
            pdf_bytes = await asyncio.to_thread(convert, target, "pdf")
        except ConvertError as e:
            status = {"missing": 501, "timeout": 504}.get(e.kind, 500)
            raise HTTPException(status_code=status, detail=str(e)) from None
        try:
            await asyncio.to_thread(out_pdf.write_bytes, pdf_bytes)
        except OSError:
            raise HTTPException(status_code=500, detail="Failed to store preview") from None

    return FileResponse(
        path=str(out_pdf),
        media_type="application/pdf",
        headers={"Content-Disposition": _content_disposition_inline(f"{target.stem}.pdf")},
    )


@files_router.post("/upload", response_model=UploadResponse)
async def upload_to_directory(
    request: Request,
    files: Annotated[list[UploadFile], File(...)],
    user_id: Annotated[str, Depends(get_current_user)],
    workspace_id: str = "default",
    session_id: str | None = None,
) -> UploadResponse:
    """Upload a batch of files into a workspace directory.

    两种落盘模式（按优先级）：
    1. 有 session_id → session 私有上传（sessions/<sid>/inbox/），chat attach 场景
    2. 无 session_id → 自动创建 session_id（返回给前端）+ session 私有上传

    目录不存在时自动 mkdir(parents=True)，upload_files 管线零改动。
    """
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded")

    import uuid as _uuid

    from prismclaw.infra.workspace_paths import resolve_session_inbox_dir
    from prismclaw.schema.session.ids import build_web_session_key

    wid = _clean_workspace_id(workspace_id)
    root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)

    auto_session_id: str | None = None
    if session_id:
        # session 私有上传（resolve_session_inbox_dir 内部做 sanitize）
        dest_root = resolve_session_inbox_dir(user_id, wid, session_id)
    else:
        # 自动创建 session_id —— 新任务先上传文件再咨询的场景
        session_id = f"{build_web_session_key(user_id, wid)}:s:{_uuid.uuid4().hex}"
        auto_session_id = session_id
        dest_root = resolve_session_inbox_dir(user_id, wid, session_id)

    # 确保目录存在（LocalSink.begin 只 mkdir dest_root/<rel> 子路径，不负责 session_root）
    dest_root.mkdir(parents=True, exist_ok=True)

    _upload = get_web_deps(request).upload_fns
    # LocalSink(workspace_root, dest_root) —— commit 返回 workspace 根相对路径
    sink = _upload["LocalSink"](root, dest_root)
    uploaded, skipped = await _upload["upload_files"](files, sink)
    return UploadResponse(
        files=[
            UploadItem(
                original_name=u["original_name"],
                path=u["path"],
                size_bytes=u["size"],
                mime_type=u.get("mime_type"),
            )
            for u in uploaded
        ],
        skipped=[SkippedItem(name=s["name"], code=s["code"]) for s in skipped],
        session_id=auto_session_id,
    )


# ---------------------------------------------------------------------------
# G4：工作区 project 区上传（POST /files/upload_project）
# ---------------------------------------------------------------------------

# 上传落点黑名单首段（统一 casefold 比对）：会话区与系统区不允许被上传写入。
# 墓碑：biz_domain 布局已废弃（业务域不再自建编排）；保留禁令防残留目录被误用，
# 确认全环境无存量后下一版本移除。点开头段一律拒绝（.work/.refs 同时被点规则覆盖）。
_UPLOAD_FORBIDDEN_FIRST_SEGS = frozenset(
    {"sessions", ".work", ".refs", DOCUMENTS_DIR_NAME, "biz_domain"}
)

# G5 保护的工作台元数据（跨域通用信封约定；文件名单一权威源在
# workspace_paths.WORKBENCH_META_FILENAME，仅工作区根这一份受保护）。
# 判定谓词统一走 workspace_paths.is_workbench_meta_rel（根级首段 casefold），
# 上传落点与文件 API 删改共用，不在各路由复制判断。


def _assert_not_workbench_meta(rel_parts: Sequence[str]) -> None:
    """G5 元数据禁令的唯一判定 + 报错：根级首段命中元数据文件名 → 400。"""
    if is_workbench_meta_rel(rel_parts):
        raise HTTPException(
            status_code=400, detail=f"{WORKBENCH_META_FILENAME} is system metadata"
        )


def _assert_dest_not_workbench_meta(root: Path, target: Path) -> None:
    """文件 API 删改禁令入口：按 resolve 后的最终落点判定。

    词法路径不折叠 ``..``：``docs/../workbench-data.json`` 首段是 ``docs``，
    折叠后恰为根级元数据文件，必须按折叠后的段判定。
    """
    try:
        rel_parts = target.resolve().relative_to(root.resolve()).parts
    except ValueError:
        return  # 越界由 _resolve_within_root 拦截
    _assert_not_workbench_meta(rel_parts)


def _assert_upload_dest_allowed(root_abs: Path, dest: Path) -> None:
    """G4 落点黑名单 + G5 元数据保护的上传侧唯一校验点，对 resolve 后的最终落点判定。

    判定基准是 **resolve 后相对工作区根的首段**，不是原始字符串：先解析符号
    链接再取相对路径做 casefold 比对，词法首段检查被 symlink 引出的落点漂移
    绕过时在这里兜底（安全审查 BLOCKER）。
    """
    resolved = dest.resolve()
    try:
        rel = resolved.relative_to(root_abs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Path escapes workspace root") from exc
    if not rel.parts:
        return  # 落点即工作区根本身（仅空 path 的落点根会走到这里）
    first = rel.parts[0]
    if first.startswith(".") or first.casefold() in _UPLOAD_FORBIDDEN_FIRST_SEGS:
        raise HTTPException(status_code=400, detail=f"Upload destination not allowed: {first}")
    # G5：根级首段命中元数据文件名（不论其后是否还有段）→ 拒绝。只拦单段会留
    # 缝——`workbench-data.json/sub` 会在根建同名目录，把元数据文件坑成不可写
    # （IsADirectoryError DoS）；_unique_dest 改名也会造出扫描不到的孤儿副本。
    _assert_not_workbench_meta(rel.parts)


def _resolve_upload_dest_root(root_abs: Path, raw_path: str) -> Path:
    """``path`` 参数 → 上传落点根目录（工作区根相对，不带 ``project/`` 前缀）。

    规范化顺序：反斜杠归一 + strip + 去前导斜杠 → ``clean_rel_path`` →
    ``PurePosixPath`` 取段。**任何段等于 ``..`` 一律 400 直接拒绝**，不做折叠
    放行：``docs/..``、``a/../sessions`` 折叠后可达系统目录，词法首段检查
    拦不住（安全审查 BLOCKER）。词法首段先判一次黑名单，resolve 后再判一次。
    """
    normalized = (raw_path or "").replace("\\", "/").strip().lstrip("/")
    cleaned = clean_rel_path(normalized) or ""
    parts = PurePosixPath(cleaned).parts  # 自动丢弃 `.` 段与尾斜杠
    if any(p == ".." for p in parts):
        raise HTTPException(status_code=400, detail="path must not contain '..'")
    if parts:
        first = parts[0]
        if first.startswith(".") or first.casefold() in _UPLOAD_FORBIDDEN_FIRST_SEGS:
            raise HTTPException(status_code=400, detail=f"Upload destination not allowed: {first}")
    dest_root = root_abs.joinpath(*parts)
    # resolve 双保险：symlink 引出的落点漂移在解析后再次判定。
    _assert_upload_dest_allowed(root_abs, dest_root)
    return dest_root


def _upload_file_dest(dest_root: Path, root_abs: Path, raw_filename: str) -> Path:
    """单个上传文件名 → 清洗后的最终落点，并套同一套黑名单校验。

    取 ``split_rel_path`` **输出**的 parts/basename（非原始名）：``path=""`` +
    ``../sessions/x``、``./sessions/x``、``sessions\\x`` 清洗后首段即
    ``sessions``，最终落点解析后相对工作区根命中黑名单 → 整请求 400
    （与 ``path`` 参数非法同语义：调用方给的路径非法）。
    """
    parts, basename = split_rel_path(raw_filename)
    dest = dest_root.joinpath(*parts, basename)
    _assert_upload_dest_allowed(root_abs, dest)
    return dest


@files_router.post("/upload_project", response_model=UploadResponse)
async def upload_to_workspace_project(
    request: Request,
    files: Annotated[list[UploadFile], File(...)],
    user_id: Annotated[str, Depends(get_current_user)],
    workspace_id: str = "default",
    path: str = "",
) -> UploadResponse:
    """批量上传到工作区 project 区任意子目录（G4）。

    ``path`` 是**工作区根相对**目录（如 ``docs``；空 = 工作区根），不带
    ``project/`` 前缀——那是模型文件工具的路径方言，本接口收 API 口径，
    ``UploadItem.path`` 同为工作区根相对路径。本端点永不建会话
    （``session_id`` 恒为 null），工作区目录必须已存在（不隐式建目录）。
    """
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded")

    wid = _clean_workspace_id(workspace_id)
    # 不走 _resolve_workspace_root（解析即 mkdir，会把任意 workspace_id 探测成
    # 垃圾目录）：本端点要求工作区目录已存在，否则 404。
    ws_dir = resolve_workspace_dir(user_id, wid)
    if not ws_dir.is_dir():
        raise HTTPException(status_code=404, detail="Workspace not found")
    root_abs = ws_dir.expanduser().resolve()

    dest_root = _resolve_upload_dest_root(root_abs, path)
    # 先整体预校验全部文件名，全部通过才落盘：任一违规整请求 400，不留半批文件。
    for uf in files:
        _upload_file_dest(dest_root, root_abs, uf.filename or "file")

    if dest_root.exists() and not dest_root.is_dir():
        raise HTTPException(status_code=400, detail="Path is not a directory")
    try:
        dest_root.mkdir(parents=True, exist_ok=True)
    except OSError:
        # 中间路径成分是已存在文件（如 path=doc2/sub 而 root/doc2 是文件）：
        # mkdir 抛 NotADirectoryError/FileExistsError，属调用方路径冲突，非 500。
        raise HTTPException(
            status_code=400, detail="path conflicts with an existing file"
        ) from None

    _upload = get_web_deps(request).upload_fns
    # LocalSink(workspace_root, dest_root) —— commit 返回工作区根相对路径
    sink = _upload["LocalSink"](root_abs, dest_root)
    uploaded, skipped = await _upload["upload_files"](files, sink)
    return UploadResponse(
        files=[
            UploadItem(
                original_name=u["original_name"],
                path=u["path"],
                size_bytes=u["size"],
                mime_type=u.get("mime_type"),
            )
            for u in uploaded
        ],
        skipped=[SkippedItem(name=s["name"], code=s["code"]) for s in skipped],
        session_id=None,  # 本端点永不建会话
    )


_COPY_MAX_FILES = 50


class CopyFilesRequest(BaseModel):
    paths: list[str] = Field(default_factory=list, max_length=_COPY_MAX_FILES)


class CopyFileItem(BaseModel):
    source_path: str
    path: str
    name: str
    size_bytes: int


class CopyFilesResponse(BaseModel):
    files: list[CopyFileItem]
    skipped: list[SkippedItem] = []


def _copy_into_dir(source: Path, dest_dir: Path) -> Path | None:
    """复制进目标目录；同名同大小视为已复制（幂等），否则追加 ``-n`` 后缀。"""
    for index in range(100):
        name = source.name if index == 0 else f"{source.stem}-{index}{source.suffix}"
        target = dest_dir / name
        try:
            if target.exists():
                if target.stat().st_size == source.stat().st_size:
                    return target
                continue
            shutil.copy2(source, target)
            return target
        except OSError:
            return None
    return None


def _copy_files_to_refs(
    root_abs: Path,
    inbox_abs: Path | None,
    dest_dir: Path,
    paths: list[str],
) -> tuple[list[CopyFileItem], list[SkippedItem]]:
    """同步复制一批文件到 `.refs/`；可能很慢，由调用方放进线程执行。"""
    files: list[CopyFileItem] = []
    skipped: list[SkippedItem] = []
    for rel in paths:
        rel_clean = (rel or "").strip().lstrip("/")
        if not rel_clean:
            continue
        try:
            source = _resolve_workspace_path(root_abs, rel_clean)
        except HTTPException:
            skipped.append(SkippedItem(name=rel_clean, code="invalid_path"))
            continue
        if not source.is_file():
            skipped.append(SkippedItem(name=rel_clean, code="invalid_path"))
            continue
        # 已经是本会话 inbox 内的文件：无需复制，直接沿用原路径
        if inbox_abs is not None and (source.parent == inbox_abs or inbox_abs in source.parents):
            try:
                size_bytes = int(source.stat().st_size)
            except OSError:
                skipped.append(SkippedItem(name=source.name, code="transfer_failed"))
                continue
            files.append(
                CopyFileItem(
                    source_path=rel_clean,
                    path=str(source.relative_to(root_abs)),
                    name=source.name,
                    size_bytes=size_bytes,
                )
            )
            continue
        target = _copy_into_dir(source, dest_dir)
        if target is None:
            skipped.append(SkippedItem(name=source.name, code="transfer_failed"))
            continue
        try:
            size_bytes = int(target.stat().st_size)
        except OSError:
            skipped.append(SkippedItem(name=source.name, code="transfer_failed"))
            continue
        files.append(
            CopyFileItem(
                source_path=rel_clean,
                path=str(target.relative_to(root_abs)),
                name=source.name,
                size_bytes=size_bytes,
            )
        )
    return files, skipped


@files_router.post("/copy", response_model=CopyFilesResponse)
async def copy_files_into_session(
    request: Request,
    payload: CopyFilesRequest,
    user_id: str = Depends(get_current_user),
    workspace_id: str = "default",
    session_id: str | None = Query(default=None),
) -> CopyFilesResponse:
    """把工作区内已有文件复制进会话的 `.refs/`（咨询框「引用文件」用）。

    有 ``session_id`` → ``sessions/<sid>/inbox/.refs/``（随会话删除清理）；
    无 ``session_id`` → 工作区根 ``.refs/``。副本不再挂在源会话目录下，
    源会话删除不会带走被引用的文件。
    """
    from prismclaw.infra.workspace_paths import resolve_session_inbox_dir

    wid = _clean_workspace_id(workspace_id)
    root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)
    root_abs = root.expanduser().resolve()

    # 引用的副本固定落 `.refs/`（点目录，list/search 都会跳过）：既不污染
    # 「引用文件」列表，也不出现在文件浏览器里。
    # 有会话 → 会话 inbox/.refs/（随会话删除一起清理）；
    # 无会话（新任务还没建会话）→ 工作区根 .refs/，不建孤儿会话目录。
    inbox_abs: Path | None = None
    if session_id:
        inbox_dir = resolve_session_inbox_dir(user_id, wid, session_id)
        inbox_abs = inbox_dir.resolve()
        dest_dir = inbox_dir / ".refs"
    else:
        dest_dir = root_abs / ".refs"
    dest_dir.mkdir(parents=True, exist_ok=True)

    # 复制可能涉及大文件，放到线程里执行，避免阻塞事件循环
    files, skipped = await asyncio.to_thread(
        _copy_files_to_refs, root_abs, inbox_abs, dest_dir, payload.paths
    )
    return CopyFilesResponse(files=files, skipped=skipped)


@files_router.post("/mkdir", response_model=SimpleOkResponse)
async def mkdir(
    payload: MkdirRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
    workspace_id: str = "default",
) -> SimpleOkResponse:
    wid = _clean_workspace_id(workspace_id)
    rel = (payload.path or "").lstrip("/")
    if not rel:
        raise HTTPException(status_code=400, detail="path required")
    root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)
    target = _resolve_workspace_path(root, rel)
    # G5：根级元数据文件名不得被同名目录占位（mkdir 会把元数据文件坑成不可写）。
    _assert_dest_not_workbench_meta(root, target)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise HTTPException(status_code=500, detail="Failed to create directory") from None
    return SimpleOkResponse()


@files_router.post("/write_text", response_model=SimpleOkResponse)
async def write_text(
    payload: WriteTextRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
    workspace_id: str = "default",
) -> SimpleOkResponse:
    wid = _clean_workspace_id(workspace_id)
    rel = (payload.path or "").lstrip("/")
    if not rel:
        raise HTTPException(status_code=400, detail="path required")
    root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)
    target = _resolve_workspace_path(root, rel)
    _assert_dest_not_workbench_meta(root, target)  # G5：根级元数据文件禁删改
    if target.exists() and not payload.overwrite:
        raise HTTPException(status_code=409, detail="File exists")
    if target.exists() and target.is_dir():
        raise HTTPException(status_code=400, detail="Path is a directory")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(payload.content, encoding="utf-8")
    except OSError:
        raise HTTPException(status_code=500, detail="Failed to write file") from None
    return SimpleOkResponse()


@files_router.post("/delete", response_model=SimpleOkResponse)
async def delete_path(
    payload: DeleteRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
    workspace_id: str = "default",
) -> SimpleOkResponse:
    wid = _clean_workspace_id(workspace_id)
    rel = (payload.path or "").lstrip("/")
    if not rel:
        raise HTTPException(status_code=400, detail="path required")
    root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)
    target = _resolve_workspace_path(root, rel)
    _assert_dest_not_workbench_meta(root, target)  # G5：根级元数据文件禁删改
    if not target.exists():
        raise HTTPException(status_code=404, detail="Path not found")
    try:
        if target.is_dir():
            if not payload.recursive and any(target.iterdir()):
                raise HTTPException(status_code=400, detail="Directory not empty")
            import shutil

            shutil.rmtree(target)
        else:
            target.unlink()
    except HTTPException:
        raise
    except OSError:
        raise HTTPException(status_code=500, detail="Failed to delete path") from None
    return SimpleOkResponse()


@files_router.post("/move", response_model=SimpleOkResponse)
async def move_path(
    payload: MoveRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
    workspace_id: str = "default",
) -> SimpleOkResponse:
    wid = _clean_workspace_id(workspace_id)
    src = (payload.src or "").lstrip("/")
    dst = (payload.dst or "").lstrip("/")
    if not src or not dst:
        raise HTTPException(status_code=400, detail="src/dst required")
    root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)
    src_p = _resolve_workspace_path(root, src)
    dst_p = _resolve_workspace_path(root, dst)
    _assert_dest_not_workbench_meta(root, src_p)  # G5：根级元数据文件禁删改（src/dst 同禁）
    _assert_dest_not_workbench_meta(root, dst_p)
    if not src_p.exists():
        raise HTTPException(status_code=404, detail="Source not found")
    if dst_p.exists() and not payload.overwrite:
        raise HTTPException(status_code=409, detail="Destination exists")
    try:
        dst_p.parent.mkdir(parents=True, exist_ok=True)
        if dst_p.exists() and payload.overwrite:
            if dst_p.is_dir():
                import shutil

                shutil.rmtree(dst_p)
            else:
                dst_p.unlink()
        src_p.replace(dst_p)
    except OSError:
        raise HTTPException(status_code=500, detail="Failed to move path") from None
    return SimpleOkResponse()


@files_router.get("/search", response_model=SearchResponse)
async def search_files(
    request: Request,
    user_id: str = Depends(get_current_user),
    workspace_id: str = "default",
    query: str = "",
    path: str = "",
    limit: int = 200,
) -> SearchResponse:
    wid = _clean_workspace_id(workspace_id)
    q = (query or "").strip()
    if not q:
        return SearchResponse(workspace_id=wid, query="", matches=[], truncated=False)
    if limit <= 0:
        limit = 200
    if limit > 2000:
        limit = 2000
    rel = (path or "").lstrip("/")
    root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)
    start = _resolve_workspace_path(root, rel) if rel else root
    if not start.exists() or not start.is_dir():
        raise HTTPException(status_code=404, detail="Path not found")
    matches: list[SearchMatch] = []
    truncated = False
    ql = q.lower()
    try:
        for p in start.rglob("*"):
            if len(matches) >= limit:
                truncated = True
                break
            name = p.name
            if name in _HIDDEN_DIR_NAMES or _is_document_store_path(p, root):
                continue
            if ql not in name.lower():
                continue
            try:
                rel_path = str(p.relative_to(root.expanduser().resolve()))
            except Exception:
                continue
            matches.append(SearchMatch(path=rel_path, kind="dir" if p.is_dir() else "file"))
    except OSError:
        raise HTTPException(status_code=500, detail="Search failed") from None
    return SearchResponse(workspace_id=wid, query=q, matches=matches, truncated=truncated)


@files_router.get("/export")
async def export_workspace_outbox(
    request: Request,
    user_id: str = Depends(_get_user_from_request),
    workspace_id: str = Query(default="default"),
    session_id: str | None = Query(default=None),
) -> StreamingResponse:
    """Stream workspace output files as a zip archive.

    If `file_paths` query params are provided, only those specific files are included.
    Otherwise, all files under sessions/*/outbox/ are exported.
    """
    wid = _clean_workspace_id(workspace_id)
    root = _resolve_workspace_root(request=request, user_id=user_id, workspace_id=wid)

    # Parse file_paths from query params (multiple values supported)
    file_paths = request.query_params.getlist("file_paths")
    file_paths = [fp for fp in file_paths if fp.strip()]

    sessions_dir = root / "sessions"
    export_files: list[tuple[str, Path]] = []

    if file_paths:
        for rel_path in file_paths:
            normalized = rel_path.strip().replace("\\", "/")
            try:
                resolved = _resolve_workspace_path(root, normalized)
            except HTTPException:
                continue
            if resolved.is_file():
                export_files.append((normalized, resolved))
    elif sessions_dir.is_dir():
        for session_dir in sessions_dir.iterdir():
            if not session_dir.is_dir():
                continue
            outbox_dir = session_dir / "outbox"
            if not outbox_dir.is_dir():
                continue
            for p in outbox_dir.rglob("*"):
                if p.is_file():
                    rel = str(p.relative_to(root))
                    export_files.append((rel, p))

    if not export_files:
        raise HTTPException(status_code=404, detail="No output files found")

    def _entry_name(rel_path: str) -> str:
        """去掉 sessions/<sid>/outbox/ 前缀，解压后直接看到交付物内容。"""
        import re as _re

        m = _re.match(r"^sessions/[^/]+/outbox/(.+)$", rel_path)
        if m:
            return m.group(1)
        return rel_path

    def _generate() -> Iterator[bytes]:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for arcname, filepath in export_files:
                zf.write(filepath, _entry_name(arcname))
        buf.seek(0)
        while True:
            chunk = buf.read(65536)
            if not chunk:
                break
            yield chunk

    # 带了 file_paths 就是「本轮交付物打包」，名字体现数量与时间；没带则是全量
    # 导出整个工作区，沿用原名。
    if file_paths:
        zip_name = f"交付物-{len(export_files)}个-{datetime.now().strftime('%Y%m%d-%H%M')}.zip"
    else:
        zip_name = f"workspace-{wid}-outbox.zip"

    return StreamingResponse(
        _generate(),
        media_type="application/zip",
        headers={"Content-Disposition": _content_disposition_attachment(zip_name)},
    )
