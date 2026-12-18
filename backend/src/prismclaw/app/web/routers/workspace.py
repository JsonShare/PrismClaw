"""Workspace API routes – extracted from routes.py (router split)."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web._routes_helpers import _clean_workspace_id
from prismclaw.app.web.deps import get_web_deps
from prismclaw.app.web.workspace_ids import RESERVED_WORKSPACE_ROOT_NAMES
from prismclaw.schema.session.ids import build_web_session_key

if TYPE_CHECKING:
    from prismclaw.schema.storage.storage_types import SessionStore

# 以下 as 显式导出：测试与既有调用方按 ws_router.* 模块属性取用，
# mypy no-implicit-reexport 要求显式声明。
from prismclaw.infra.workspace_paths import resolve_user_root as resolve_user_root
from prismclaw.runtime.facade.security import (
    VALID_TIER_VALUES,
)
from prismclaw.runtime.facade.security import (
    load_workspace_meta as load_workspace_meta,
)
from prismclaw.runtime.facade.security import (
    workspace_meta_file as workspace_meta_file,
)
from prismclaw.schema.content.workspace import SandboxTier

logger = logging.getLogger(__name__)

_DEFAULT_TIER_VALUE = SandboxTier.STANDARD.value

# ---------------------------------------------------------------------------
# Workspace constants
# ---------------------------------------------------------------------------

_WORKSPACE_SESSIONS_DIR = "sessions"  # 🆕 session 级根目录
_SESSION_OUTBOX_SUBDIR = "outbox"  # 🆕 sessions/<sid>/outbox/

# Sub-directory names excluded from recursive output scanning (any depth).
_EXCLUDED_OUTBOX_SUBDIRS = frozenset(
    {
        ".git",
        ".work",
        "node_modules",
        "tmp",
        "inbox",
    }
)

# 保留名集合的唯一定义在 ``workspace_ids.RESERVED_WORKSPACE_ROOT_NAMES``
# （files 路由收口点守卫与本 CRUD 面共用一份，禁止再定义第二份）。
# 比较一律 ``name.casefold()``（理由见该常量定义处注释）。


# ---------------------------------------------------------------------------
# Workspace metadata helpers
# ---------------------------------------------------------------------------

# 工作区展示名白名单：与前端新建/重命名校验（ServerWorkspaceManager）保持一致，
# 后端不得只查长度。空白只收半角/全角空格，不收 \s 全集——换行、制表符会破坏
# 列表/弹层排版；两端正则逐字一致，改一处必须同步另一处。
_WORKSPACE_NAME_ALLOWED_RE = re.compile(r"^[\u4e00-\u9fa5a-zA-Z0-9 \u3000_-]+$")

# user_root 粒度的进程内元数据写锁。load→modify→save 是全文件 RMW，并发改名/
# 创建/删除会互相覆盖条目；锁必须覆盖整个 RMW 序列，而非只锁 save。
# 边界：仅防单进程内并发（单进程 Web 部署下足够）；多进程部署需文件锁，本方案不引入。
_META_LOCKS_GUARD = threading.Lock()
_META_LOCKS: dict[Path, threading.Lock] = {}


@contextlib.contextmanager
def _workspace_meta_write_lock(user_root: Path) -> Iterator[None]:
    key = user_root.resolve()
    with _META_LOCKS_GUARD:
        lock = _META_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _META_LOCKS[key] = lock
    with lock:
        yield


def _clean_workspace_name(raw: str) -> str:
    """校验并归一化工作区展示名；非法一律 400（与前端创建校验同规则）。"""
    name = raw.strip()
    if not name:
        raise HTTPException(status_code=400, detail="workspace name must not be empty")
    if len(name) > 64:
        raise HTTPException(status_code=400, detail="workspace name too long (max 64)")
    if not _WORKSPACE_NAME_ALLOWED_RE.fullmatch(name):
        raise HTTPException(status_code=400, detail="workspace name contains invalid characters")
    return name


def _save_workspace_meta(user_root: Path, meta: dict[str, dict[str, str]]) -> None:
    """原子写工作区元数据：同目录临时文件 + ``os.replace``。

    直写 ``write_text`` 在写一半崩溃时会让 ``load_workspace_meta`` 读到残缺 JSON
    而返回空 dict——所有工作区展示名一次性丢失。``os.replace`` 在同一文件系统内
    是原子替换，读者要么看到完整的旧文件、要么看到完整的新文件。
    """
    p = workspace_meta_file(user_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {"workspaces": meta, "updated_at_ms": int(time.time() * 1000)}
    fd, tmp_name = tempfile.mkstemp(dir=p.parent, prefix=".workspaces.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False, indent=2))
        os.replace(tmp_name, p)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _workspace_created_ms(entry: dict[str, str], ws_dir: Path) -> float:
    """工作区创建时间（秒），用于列表排序。

    优先取元数据里持久化的 ``created_at_ms``；元数据缺失（元数据功能上线前创建、
    或目录为手工创建）时退回目录 birth time，再退回 mtime。尽力而为：读取失败
    返回 ``inf``，让该工作区稳定排到最后而不是破坏整个列表。
    """
    raw = entry.get("created_at_ms")
    if raw:
        try:
            return int(raw) / 1000
        except (TypeError, ValueError):
            pass
    try:
        st = ws_dir.stat()
    except OSError:
        return float("inf")
    birth = getattr(st, "st_birthtime", None)
    if isinstance(birth, (int, float)) and birth > 0:
        return float(birth)
    return float(st.st_mtime)


# ---------------------------------------------------------------------------
# G3：删除工作区级联清理会话
# ---------------------------------------------------------------------------

# 每轮枚举一页的会话数。每轮都从 offset=0 取第一页（收集后整批删），
# 页大小只影响单轮批量与内存占用，不影响正确性。
_SESSION_CLEANUP_PAGE_LIMIT = 200
# 死墙残余加固：首页空页时的大窗口复查 limit。连续 ≥ 页大小的死条目排在活会话
# 前时，首页全死、过滤后为空页，但活会话还在死墙后面；大窗口能一次翻过死墙
# 看到活会话。正常场景复查直接返回空，仅多一次查询。
_SESSION_CLEANUP_WIDE_LIMIT = 100_000


async def _workspace_has_running_sessions(web_deps: object, session_key: str) -> bool:
    """该工作区是否有在途 run（G3 规则 1，可行判法）。

    运行态可按工作区过滤，无需逐会话查：

    - 会话/对话 id 恒为 ``web:{user}:{wid}:{...}``（``_resolve_conversation_identity``
      的拼接约定，裸 id 一律补 ``{session_key}:`` 前缀），故 ``{session_key}:``
      前缀即工作区粒度——与 ``/conversations/running``（routes.py）按
      ``web:{user}:`` 用户粒度聚合 ``SessionQueue.list_running_conversations()``
      与 ``RunPresence.list_active(prefix)`` 是同一判法，只是前缀更长；
    - 裸 group key（``web:{user}:{wid}`` 本身即会话 id，见
      ``derive_memory_session_key`` 约定）另按整串精确判活。

    只认确定的"运行中"：presence 的 Redis 读失败在其内部吞掉并返回 idle/空
    列表（既有语义"提示、不参与正确性判定"），unknown/不可读不阻断删除，
    否则 Redis 故障会让工作区永久删不掉。
    """
    prefix = f"{session_key}:"
    queue = getattr(web_deps, "session_queue", None)
    if queue is not None:
        if queue.is_conversation_running(session_key):
            return True
        if any(str(cid).startswith(prefix) for cid in queue.list_running_conversations()):
            return True
    presence = getattr(web_deps, "run_presence", None)
    if presence is not None:
        if await presence.list_active(prefix):
            return True
        if await presence.read(session_key) == "active":
            return True
    return False


async def _cleanup_workspace_sessions(store: SessionStore, session_key: str) -> tuple[int, int]:
    """枚举并删除 ``session_key`` 历史索引下的全部会话（G3 规则 3-4）。

    枚举-删除模式（防漏删，硬规则）：每轮 ``offset=0`` 取第一页 → 收集该批 sid
    → 整批 ``delete_session`` → 下一轮，直到返回**空列表**。禁止递增 offset 边
    翻页边删——``delete_session`` 会 zrem、``list_session_history`` 内部惰性 zrem
    死引用，ZSET 每轮严格缩短，offset 前移会跳条（250 条删前 200 漏 50）。
    终止条件是空列表而不是"不足一页"：死条目被过滤会让页变短，而活会话仍在
    后面。空页还不能直接终止（死墙残余）：连续死条目排活会话前时首页全死、
    过滤后为空页，活会话仍在死墙后面——空页先用大窗口（``_SESSION_CLEANUP_WIDE_LIMIT``）
    复查一次，能翻过死墙看到活会话则继续，仍空才终止。``seen`` 防死循环：
    单条 ``delete_session`` 失败后该 sid 留在索引里会被再次取到，重复 sid 跳过；
    一轮拿不到任何新 sid 即终止，不空转。

    计数口径：``deleted`` 只计 ``delete_session`` 返回 ``True``；返回 ``False``
    （header 已被并发清理，幂等无害）不计 deleted 也不计 failed，只有异常才计
    ``failed``。单条失败计数后继续，不抛出；整轮枚举失败由调用方兜底（清理失败
    不阻断工作区删除，与 ``cleanup_working_dir_fn`` 同为 best-effort 口径）。
    """
    deleted = 0
    failed = 0
    seen: set[str] = set()
    while True:
        page = await store.list_session_history(
            session_key, limit=_SESSION_CLEANUP_PAGE_LIMIT, offset=0
        )
        if not page:
            # 死墙残余加固：首页空页不立即终止，大窗口复查一次（见 docstring）。
            page = await store.list_session_history(
                session_key, limit=_SESSION_CLEANUP_WIDE_LIMIT, offset=0
            )
            if not page:
                return deleted, failed
        batch = [s.session_id for s in page if s.session_id not in seen]
        if not batch:
            # 全是已处理过的残留（删除失败的 sid 会留在索引里被再次取到），
            # 继续只会空转。
            return deleted, failed
        seen.update(batch)
        for sid in batch:
            try:
                result = await store.delete_session(sid)
                if result is True:
                    deleted += 1
                # False：header 已被并发清理，幂等无害，不计数
            except Exception as _err:  # 单条失败不阻断其余清理
                failed += 1
                logger.warning("delete session %s during workspace cleanup failed: %s", sid, _err)


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class WorkspaceItem(BaseModel):
    id: str
    name: str
    sandbox_tier: str = _DEFAULT_TIER_VALUE


class WorkspacesResponse(BaseModel):
    workspaces: list[WorkspaceItem]


class CreateWorkspaceRequest(BaseModel):
    id: str
    name: str | None = None
    sandbox_tier: str | None = None


# create 与 patch（改名）共用同一响应模型（减法：不为改名单独再建一个）。
class WorkspaceResponse(BaseModel):
    workspace: WorkspaceItem


class RenameWorkspaceRequest(BaseModel):
    name: str


class OutboxFileItem(BaseModel):
    workspace_id: str
    workspace_name: str
    rel_path: str
    name: str
    ext: str
    type: str
    size_bytes: int
    mtime_ms: int
    source_session_id: str | None = None
    source_session_title: str | None = None


class OutboxResponse(BaseModel):
    truncated: bool
    items: list[OutboxFileItem]


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

workspace_router = APIRouter(tags=["workspace"])


@workspace_router.get("/workspaces", response_model=WorkspacesResponse)
async def list_workspaces(
    request: Request,
    user_id: str = Depends(get_current_user),
) -> WorkspacesResponse:
    user_root = resolve_user_root(user_id)

    items: list[WorkspaceItem] = [WorkspaceItem(id="default", name="默认工作区")]
    meta = load_workspace_meta(user_root)
    # 自定义工作区按创建时间升序（先建的在前）；默认工作区固定置顶。
    custom: list[tuple[float, WorkspaceItem]] = []

    if user_root.is_dir():
        for p in user_root.iterdir():
            if not p.is_dir():
                continue
            # Skip the container's non-workspace entries (default is added
            # explicitly above; ".work" and any legacy flat folders are
            # never custom workspaces). 保留名比较一律 casefold：macOS/Windows
            # 上 `Sessions` 目录即系统 `sessions/`，不得被列为工作区。
            if p.name.casefold() in RESERVED_WORKSPACE_ROOT_NAMES or p.name.startswith("."):
                continue
            try:
                wid = _clean_workspace_id(p.name)
            except HTTPException:
                continue
            if wid.casefold() == "default":
                continue
            entry = meta.get(wid, {})
            name = entry.get("name") or wid
            tier = entry.get("sandbox_tier") or _DEFAULT_TIER_VALUE
            custom.append(
                (
                    _workspace_created_ms(entry, p),
                    WorkspaceItem(id=wid, name=name, sandbox_tier=tier),
                )
            )

    custom.sort(key=lambda t: (t[0], t[1].name.lower()))
    items.extend(item for _, item in custom)
    return WorkspacesResponse(workspaces=items)


def _categorize_ext(ext: str) -> str:
    """Map a file extension to a coarse category used by the outbox view."""
    e = (ext or "").strip().lower().lstrip(".")
    docs = {"doc", "docx", "pdf", "md", "txt", "rtf", "pdoc"}
    sheets = {"xls", "xlsx", "csv", "tsv"}
    slides = {"ppt", "pptx", "key"}
    images = {"png", "jpg", "jpeg", "gif", "svg", "webp"}
    web = {"html", "htm"}
    code = {
        "js",
        "jsx",
        "ts",
        "tsx",
        "mjs",
        "cjs",
        "py",
        "java",
        "jar",
        "css",
        "sql",
        "yml",
        "yaml",
        "xml",
        "json",
    }
    if e in docs:
        return "document"
    if e in sheets:
        return "spreadsheet"
    if e in slides:
        return "slide"
    if e in images:
        return "image"
    if e in web:
        return "web"
    if e in code:
        return "code"
    return "other"


@workspace_router.get("/workspaces/outbox", response_model=OutboxResponse)
async def list_workspace_outbox(
    request: Request,
    user_id: str = Depends(get_current_user),
    workspace_id: str = Query(default="all"),
) -> OutboxResponse:
    """Aggregate deliverable files across workspaces (scans ``outbox/`` only).

    - ``workspace_id=all`` (default) aggregates every workspace.
    - Excludes system sub-directories at any depth.
    - Purely read-only; never mutates the filesystem.
    """
    user_root = resolve_user_root(user_id)
    meta = load_workspace_meta(user_root)

    targets: list[tuple[str, str]] = []
    if workspace_id and workspace_id != "all":
        # 不再静默回落 default（复验 MINOR）：保留名/非法 id 回落 default 会
        # 误扫默认工作区的 outbox 并掩盖调用方传错；非法/保留 id 一律显式 400
        # （保留名守卫在 _clean_workspace_id 收口点）。
        wid = _clean_workspace_id(workspace_id)
        targets.append((wid, meta.get(wid, {}).get("name") or wid))
    else:
        targets.append(("default", "默认工作区"))
        if user_root.is_dir():
            for p in user_root.iterdir():
                if not p.is_dir():
                    continue
                if p.name.casefold() in RESERVED_WORKSPACE_ROOT_NAMES or p.name.startswith("."):
                    continue
                try:
                    wid = _clean_workspace_id(p.name)
                except HTTPException:
                    continue
                if wid.casefold() == "default":
                    continue
                targets.append((wid, meta.get(wid, {}).get("name") or wid))

    MAX_ITEMS = 2000  # noqa: N806 - 函数内上限常量
    items: list[OutboxFileItem] = []
    for wid, wname in targets:
        sessions_dir = user_root / wid / _WORKSPACE_SESSIONS_DIR
        if not sessions_dir.is_dir():
            continue
        for session_dir in sessions_dir.iterdir():
            if not session_dir.is_dir():
                continue
            sid = session_dir.name
            outbox_dir = session_dir / _SESSION_OUTBOX_SUBDIR
            if not outbox_dir.is_dir():
                continue
            for p in outbox_dir.rglob("*"):
                if not p.is_file():
                    continue
                rel = p.relative_to(outbox_dir)
                if any(part in _EXCLUDED_OUTBOX_SUBDIRS for part in rel.parts[:-1]):
                    continue
                try:
                    stat = p.stat()
                except OSError:
                    continue
                ext = rel.suffix.lstrip(".")
                # 路径相对 workspace 根：sessions/<sid>/outbox/<相对路径>，
                # 与 /api/files/raw、/api/files/download、导出接口解析口径一致。
                rel_path = (
                    f"{_WORKSPACE_SESSIONS_DIR}/{sid}/{_SESSION_OUTBOX_SUBDIR}/{rel.as_posix()}"
                )
                items.append(
                    OutboxFileItem(
                        workspace_id=wid,
                        workspace_name=wname,
                        rel_path=rel_path,
                        name=p.name,
                        ext=ext,
                        type=_categorize_ext(ext),
                        size_bytes=stat.st_size,
                        mtime_ms=int(stat.st_mtime * 1000),
                        source_session_id=sid,  # 🆕 直接从目录名拿到！
                        source_session_title=None,  # 如需标题再补 Redis 查询
                    )
                )
                if len(items) >= MAX_ITEMS:
                    break
            if len(items) >= MAX_ITEMS:
                break
        if len(items) >= MAX_ITEMS:
            break

    return OutboxResponse(truncated=len(items) >= MAX_ITEMS, items=items)


@workspace_router.post("/workspaces", response_model=WorkspaceResponse)
async def create_workspace(
    payload: CreateWorkspaceRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> WorkspaceResponse:
    wid = _clean_workspace_id(payload.id)
    if wid.casefold() in RESERVED_WORKSPACE_ROOT_NAMES or wid.startswith("."):
        # 这些名字与 user_root 根下的系统/staging 目录冲突，创建后既会互相覆盖、
        # 也不会出现在列表里（被 reserved 过滤），直接拒绝。保留名比较 casefold：
        # `Default`/`Sessions` 等大小写变体在 macOS/Windows 上与系统目录同名，
        # 必须同样拒绝（不是映射成 default——语义是 400 拒绝）。
        raise HTTPException(status_code=400, detail=f"workspace id '{wid}' is reserved")

    user_root = resolve_user_root(user_id)
    ws_dir = user_root / wid
    if ws_dir.exists() and not ws_dir.is_dir():
        raise HTTPException(status_code=409, detail="Workspace path exists and is not a directory")
    if ws_dir.exists():
        # 同 id 目录已存在 → 409，而不是沿用旧语义覆盖 meta 并重置 created_at_ms
        # （那是数据破坏：既有工作区的创建时间被改掉、列表排序跳变）。
        # 调用方按 409 换 id 重试（前端 handleCreateServerWorkspace 既有换后缀逻辑）。
        raise HTTPException(status_code=409, detail="workspace already exists")
    # 名称校验与 PATCH 同走 _clean_workspace_name（正则 + 长度）：直连 API 不再
    # 能建出 rename 会拒绝的名字。未提供名称（None/纯空白）仍回落 id。读侧容忍
    # 历史不合规名（load_workspace_meta / list 均不校验，仅显示层存在），本校验
    # 只卡新建，不影响存量。
    name = (
        _clean_workspace_name(payload.name)
        if isinstance(payload.name, str) and payload.name.strip()
        else wid
    )
    # 档位：未指定 → STANDARD；指定了非法值 → 400，拒绝静默回退。
    # 校验必须在 mkdir 之前：非法档位 400 时若已建目录，目录会留下，而同 id
    # 再建会被"已存在 409"永久封死。
    tier = _DEFAULT_TIER_VALUE
    if payload.sandbox_tier is not None:
        if payload.sandbox_tier not in VALID_TIER_VALUES:
            raise HTTPException(
                status_code=400,
                detail=f"invalid sandbox_tier '{payload.sandbox_tier}'; "
                f"expected one of {sorted(VALID_TIER_VALUES)}",
            )
        tier = payload.sandbox_tier
    ws_dir.mkdir(parents=True, exist_ok=True)
    # Persist display metadata so the friendly name survives restarts instead
    # of degrading to the raw directory id on next list.
    with _workspace_meta_write_lock(user_root):
        # 锁内复查目录仍在（G 终审）：并发 delete 的删除后复查 rmtree 可能刚把
        # 锁外 mkdir 的目录删掉，直接写 meta 会留下无目录的幽灵条目——补建后
        # 再写，create 契约：返回成功则目录与 meta 同在。
        if not ws_dir.is_dir():
            ws_dir.mkdir(parents=True, exist_ok=True)
        meta = load_workspace_meta(user_root)
        meta[wid] = {
            "name": name,
            "created_at_ms": str(int(time.time() * 1000)),
            "sandbox_tier": tier,
        }
        _save_workspace_meta(user_root, meta)
    return WorkspaceResponse(workspace=WorkspaceItem(id=wid, name=name, sandbox_tier=tier))


@workspace_router.patch("/workspaces/{workspace_id}", response_model=WorkspaceResponse)
async def rename_workspace(
    workspace_id: str,
    payload: RenameWorkspaceRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> WorkspaceResponse:
    """工作区改名（G1）：只改 ``workspaces.json`` 中该 id 的展示名。

    不动目录名、不动任何文件、不动会话——workspace id 是路径与所有 API 的主键。
    保留既有 ``created_at_ms``/``sandbox_tier``；meta 无条目的历史目录只写 ``name``，
    不伪造 ``created_at_ms``（列表读取自动回退目录 birth time）。
    """
    wid = _clean_workspace_id(workspace_id)
    if wid.casefold() == "default":
        # 默认工作区名称固定「默认工作区」，不可改。casefold：`Default` 等
        # 变体在 macOS/Windows 上就是 default 目录，同样拒绝。
        raise HTTPException(status_code=400, detail="default workspace cannot be renamed")
    if wid.casefold() in RESERVED_WORKSPACE_ROOT_NAMES or wid.startswith("."):
        # 与 POST 的 reserved 检查同口径：sessions/.work/biz_domain 是 user_root
        # 根下的系统目录而非工作区，给它们写 name 条目会污染 meta。
        raise HTTPException(status_code=400, detail=f"workspace id '{wid}' is reserved")
    name = _clean_workspace_name(payload.name)

    user_root = resolve_user_root(user_id)
    ws_dir = user_root / wid
    with _workspace_meta_write_lock(user_root):
        # 目录存在性判断必须在写锁内（G 终审）：锁外检查与写 meta 之间 delete
        # 可能已完成 rmtree，锁外判定会写入无目录的幽灵 meta 条目。
        # is_dir 先判（单次 stat 定生死），exists 仅用于 404/409 消歧——
        # exists→is_dir 两次 stat 会被并发 rmtree 插入，误报 409。
        if not ws_dir.is_dir():
            if ws_dir.exists():
                raise HTTPException(
                    status_code=409, detail="Workspace path exists and is not a directory"
                )
            raise HTTPException(status_code=404, detail="workspace not found")
        meta = load_workspace_meta(user_root)
        entry = meta.get(wid)
        if entry is None:
            entry = {}
            meta[wid] = entry
        entry["name"] = name
        _save_workspace_meta(user_root, meta)
    tier = entry.get("sandbox_tier") or _DEFAULT_TIER_VALUE
    return WorkspaceResponse(workspace=WorkspaceItem(id=wid, name=name, sandbox_tier=tier))


@workspace_router.delete("/workspaces/{workspace_id}")
async def delete_workspace(
    workspace_id: str,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, bool | int]:
    """删除工作区（G3）：级联清理该工作区的 Redis 会话后删目录与 meta 条目。

    响应 ``{"ok": True, "deleted_sessions": <int>, "failed_sessions": <int>}``；
    会话清理是 best-effort，失败不阻断工作区删除（``failed_sessions > 0`` 时
    调用方应提示"部分会话清理失败"，不静默）。``ok: False`` 表示目录最终
    删除失败（rmtree 含复活复查全部失败）：目录与 meta 均保留、可重试，
    HTTP 仍 200（前端按 ``ok`` 分支提示重试，保持兼容）。

    已知边界（设计 §3.2，明确不做）：subagent 子会话（``subagent:`` 前缀）
    不在 ``web:{user}:{wid}`` 历史索引内，不扫描清理（其 header/entries 带
    TTL 会过期，磁盘目录随 rmtree 删除）；``delete_session`` 不删事件日志，
    属既有语义不在此扩大清理面；记忆桶、定时任务不在本接口。
    """
    wid = _clean_workspace_id(workspace_id)
    if wid.casefold() == "default":
        # casefold：`Default`/`DEFAULT` 等变体在 macOS/Windows 上就是 default
        # 目录，rmtree 会删掉默认工作区——同样 400 拒绝（不映射成 default）。
        raise HTTPException(status_code=400, detail="default workspace cannot be deleted")
    if wid.casefold() in RESERVED_WORKSPACE_ROOT_NAMES or wid.startswith("."):
        # 与 POST/PATCH 的 reserved 检查同口径：sessions/.work/biz_domain 是
        # user_root 根下的系统目录而非工作区，rmtree 会毁掉系统数据。
        raise HTTPException(status_code=400, detail=f"workspace id '{wid}' is reserved")

    user_root = resolve_user_root(user_id)
    ws_dir = user_root / wid
    if not ws_dir.exists():
        raise HTTPException(status_code=404, detail="workspace not found")
    if not ws_dir.is_dir():
        raise HTTPException(status_code=400, detail="workspace path is not a directory")

    # WebDeps 取不到按缺省处理（直连调用/装配缺失）：运行态检查与会话清理
    # 降级为能力缺口，如实计失败，不阻断删除。
    try:
        _web_deps = get_web_deps(request)
    except Exception:
        _web_deps = None

    session_key = build_web_session_key(user_id, wid)

    # ── G3 规则 1：在途 run 检查 ──────────────────────────────────────
    # 该工作区有正在执行的会话 → 409，目录与会话均不删：rmtree 后 run 仍会
    # 继续写盘/写 Redis，把孤儿目录复活（删除与 run 并发窗口必须封死）。
    # 判法依据见 _workspace_has_running_sessions 注释。
    if _web_deps is not None and await _workspace_has_running_sessions(_web_deps, session_key):
        raise HTTPException(status_code=409, detail="workspace has running sessions")

    # ── G3 规则 3-5：级联清理该工作区的 Redis 会话（best-effort）──────
    deleted_sessions = 0
    failed_sessions = 0
    store = getattr(_web_deps, "session_store", None) if _web_deps is not None else None
    if store is not None:
        try:
            deleted_sessions, failed_sessions = await _cleanup_workspace_sessions(
                store, session_key
            )
        except Exception as _err:  # 枚举整体失败也照删工作区，不阻断
            failed_sessions = 1
            logger.warning("workspace session cleanup failed for %s: %s", session_key, _err)
    else:
        # store 缺失 = 会话清理能力缺口：计 1 个失败如实上报，不假装清理成功。
        failed_sessions = 1
        logger.warning("no session_store available; skip session cleanup for %s", session_key)

    # Clean persisted oversized tool results so they don't leak after delete.
    # Cloud workspaces own their tool_results subdir under ws_dir, so a single
    # cleanup target is sufficient (no separate bound-root path anymore).
    try:
        # 免除：通过 WebDeps 注入的函数引用获取，不再直接 import engine 内部
        _cleanup = (
            getattr(_web_deps, "cleanup_working_dir_fn", None) if _web_deps is not None else None
        )
        if _cleanup is not None:
            await _cleanup(ws_dir)
    except Exception as _err:  # best-effort; never block the delete
        logger.warning("cleanup tool_results failed for %s: %s", ws_dir, _err)

    shutil.rmtree(ws_dir, ignore_errors=True)
    if ws_dir.exists():
        # G4 上传的 mkdir(parents=True) 副作用与删除并发会复活工作区目录
        # （设计 §6 竞态窗口），删除后复查一次，复活则再删。
        shutil.rmtree(ws_dir, ignore_errors=True)

    if ws_dir.exists():
        # 最终复查目录仍在 = rmtree（含复活复查）全部失败（复验 MINOR）：
        # 如实上报 ok:false（HTTP 仍 200，前端按 ok 分支提示重试），且
        # **meta 不删**——展示名保留，残留目录在列表里仍可见、可重试删除。
        # 此时清 meta 就是"成功上报+目录残留+展示名丢失"，残留目录失去
        # 展示名、列表里退化成裸 id 且无人再发现。
        logger.warning("workspace rmtree failed, dir remains: %s", ws_dir)
        return {
            "ok": False,
            "deleted_sessions": deleted_sessions,
            "failed_sessions": failed_sessions,
        }

    # Drop persisted display metadata so the deleted id doesn't reappear as a
    # ghost entry if the directory is later recreated without a name.
    # meta 清理放在 rmtree 成功（最终复查目录不存在）之后、且在写锁内
    # （G 终审）：rename/create 的写 meta 临界区都在锁内复查/补目录——它们若在
    # 本锁前写入条目，这里必然随后清掉；若在本锁后进入，会因目录已删而 404
    # （rename）——三条交错路径都不产生无目录的幽灵 meta 条目。
    with _workspace_meta_write_lock(user_root):
        meta = load_workspace_meta(user_root)
        if wid in meta:
            del meta[wid]
            _save_workspace_meta(user_root, meta)
    return {"ok": True, "deleted_sessions": deleted_sessions, "failed_sessions": failed_sessions}
