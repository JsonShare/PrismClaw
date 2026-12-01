"""Workspace API routes – extracted from routes.py (router split)."""

from __future__ import annotations

import json
import logging
import shutil
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web._routes_helpers import _clean_workspace_id
from prismclaw.app.web.deps import get_web_deps
from prismclaw.engine.security.gate.policies import WorkspaceTag
from prismclaw.infra.workspace_paths import resolve_user_root
from prismclaw.schema.content.workspace import SandboxTier

logger = logging.getLogger(__name__)

# 合法档位值：与 SandboxTier 保持单一来源，避免 JSON 里写入无法解析的档位。
_VALID_TIER_VALUES = frozenset(t.value for t in SandboxTier)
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

# Names directly under user_root that are NOT custom workspaces.
# workspace 根只剩 sessions/ biz_domain/ .work/ + 用户项目文件，
# 系统子目录一律收进 .work/。
_RESERVED_WORKSPACE_ROOT_NAMES = frozenset(
    {
        "default",
        ".work",
        _WORKSPACE_SESSIONS_DIR,
        "biz_domain",
    }
)


# ---------------------------------------------------------------------------
# Workspace metadata helpers
# ---------------------------------------------------------------------------


def _workspace_meta_file(user_root: Path) -> Path:
    """Path to the cloud workspace metadata store (``workspaces.json``).

    Replaces the legacy ``workspace_bindings.json``, which bound cloud workspace
    ids to local filesystem paths. Cloud workspaces are server-managed
    directories under ``user_root``; this file persists only display metadata
    (friendly name + creation timestamp) so listings survive restarts instead
    of falling back to the raw directory id.

    The metadata lives directly under the user root as
    ``web_<user_id>/workspaces.json`` — not inside ``.work/``.
    """
    return user_root / "workspaces.json"


def _load_workspace_meta(user_root: Path) -> dict[str, dict[str, str]]:
    """Return cloud workspace metadata keyed by workspace id.

    Each value may carry ``name``, ``created_at_ms`` and ``sandbox_tier``
    (all stored as strings for JSON stability). Missing/corrupt files yield
    an empty dict.
    """
    p = _workspace_meta_file(user_root)
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    workspaces = raw.get("workspaces")
    if not isinstance(workspaces, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for k, v in workspaces.items():
        if not isinstance(k, str) or not isinstance(v, dict):
            continue
        item: dict[str, str] = {}
        name_value = v.get("name")
        if isinstance(name_value, str) and name_value.strip():
            item["name"] = name_value.strip()
        created_value = v.get("created_at_ms")
        # create_workspace 写入的是数字字符串，这里必须同时接受 int/float 与
        # 数字字符串，否则 created_at_ms 在存取循环中被静默丢弃、永远取不回。
        if isinstance(created_value, str | int | float) and not isinstance(created_value, bool):
            try:
                created_num = float(created_value)
            except (TypeError, ValueError):
                created_num = None
            if created_num is not None and created_num >= 0:
                item["created_at_ms"] = str(int(created_num))
        tier_value = v.get("sandbox_tier")
        if isinstance(tier_value, str) and tier_value in _VALID_TIER_VALUES:
            item["sandbox_tier"] = tier_value
        if item:
            out[k] = item
    return out


def _save_workspace_meta(user_root: Path, meta: dict[str, dict[str, str]]) -> None:
    p = _workspace_meta_file(user_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {"workspaces": meta, "updated_at_ms": int(time.time() * 1000)}
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def resolve_workspace_sandbox_tier(user_id: str, workspace_id: str) -> SandboxTier:
    """解析工作区配置的沙箱档位。

    这是「工作区 → 档位」的**唯一权威解析点**：chat_runner 等 delivery 层
    一律经它取档位，不要在别处直接读 ``workspaces.json``。

    内部委托 :func:`build_workspace_tag`，保证档位与 ``template_id`` 由同一
    份元数据、同一套映射推导出来，不会出现「STRICT 档却路由到 default 容器」。
    """
    return resolve_workspace_tag(user_id, workspace_id).sandbox_tier


def resolve_workspace_tag(user_id: str, workspace_id: str) -> WorkspaceTag:
    """解析工作区的完整安全标签（档位 + 容器模板 + 写权限标志）。

    **运行期唯一权威构造点**：``RunRequest.workspace_tag`` 由 delivery 层经此
    获得，下游 ``ws_kind()``（容器路由）、``RuleGate``（外部写拦截）、
    bwrap（隔离档位）全部从同一对象取值。
    """
    from prismclaw.engine.security.gate.workspace_tag_factory import build_workspace_tag

    meta = _load_workspace_meta(resolve_user_root(user_id))
    return build_workspace_tag(
        workspace_id=workspace_id,
        owner_id=user_id,
        meta=meta.get(workspace_id),
    )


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


class CreateWorkspaceResponse(BaseModel):
    workspace: WorkspaceItem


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
    meta = _load_workspace_meta(user_root)
    # 自定义工作区按创建时间升序（先建的在前）；默认工作区固定置顶。
    custom: list[tuple[float, WorkspaceItem]] = []

    if user_root.is_dir():
        for p in user_root.iterdir():
            if not p.is_dir():
                continue
            # Skip the container's non-workspace entries (default is added
            # explicitly above; ".work" and any legacy flat folders are
            # never custom workspaces).
            if p.name in _RESERVED_WORKSPACE_ROOT_NAMES or p.name.startswith("."):
                continue
            try:
                wid = _clean_workspace_id(p.name)
            except HTTPException:
                continue
            if wid == "default":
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
    docs = {"doc", "docx", "pdf", "md", "txt", "rtf"}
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
    meta = _load_workspace_meta(user_root)

    targets: list[tuple[str, str]] = []
    if workspace_id and workspace_id != "all":
        try:
            wid = _clean_workspace_id(workspace_id)
        except HTTPException:
            wid = "default"
        targets.append((wid, meta.get(wid, {}).get("name") or wid))
    else:
        targets.append(("default", "默认工作区"))
        if user_root.is_dir():
            for p in user_root.iterdir():
                if not p.is_dir():
                    continue
                if p.name in _RESERVED_WORKSPACE_ROOT_NAMES or p.name.startswith("."):
                    continue
                try:
                    wid = _clean_workspace_id(p.name)
                except HTTPException:
                    continue
                if wid == "default":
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


@workspace_router.post("/workspaces", response_model=CreateWorkspaceResponse)
async def create_workspace(
    payload: CreateWorkspaceRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> CreateWorkspaceResponse:
    wid = _clean_workspace_id(payload.id)
    if wid in _RESERVED_WORKSPACE_ROOT_NAMES or wid.startswith("."):
        # 这些名字与 user_root 根下的系统/staging 目录冲突，创建后既会互相覆盖、
        # 也不会出现在列表里（被 reserved 过滤），直接拒绝。
        raise HTTPException(status_code=400, detail=f"workspace id '{wid}' is reserved")

    user_root = resolve_user_root(user_id)
    ws_dir = user_root / wid
    if ws_dir.exists() and not ws_dir.is_dir():
        raise HTTPException(status_code=409, detail="Workspace path exists and is not a directory")
    ws_dir.mkdir(parents=True, exist_ok=True)

    name = payload.name.strip() if isinstance(payload.name, str) and payload.name.strip() else wid
    # 档位：未指定 → STANDARD；指定了非法值 → 400，拒绝静默回退。
    tier = _DEFAULT_TIER_VALUE
    if payload.sandbox_tier is not None:
        if payload.sandbox_tier not in _VALID_TIER_VALUES:
            raise HTTPException(
                status_code=400,
                detail=f"invalid sandbox_tier '{payload.sandbox_tier}'; "
                f"expected one of {sorted(_VALID_TIER_VALUES)}",
            )
        tier = payload.sandbox_tier
    # Persist display metadata so the friendly name survives restarts instead
    # of degrading to the raw directory id on next list.
    meta = _load_workspace_meta(user_root)
    meta[wid] = {
        "name": name,
        "created_at_ms": str(int(time.time() * 1000)),
        "sandbox_tier": tier,
    }
    _save_workspace_meta(user_root, meta)
    return CreateWorkspaceResponse(workspace=WorkspaceItem(id=wid, name=name, sandbox_tier=tier))


@workspace_router.delete("/workspaces/{workspace_id}")
async def delete_workspace(
    workspace_id: str,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> dict[str, bool]:
    wid = _clean_workspace_id(workspace_id)
    if wid == "default":
        raise HTTPException(status_code=400, detail="default workspace cannot be deleted")

    user_root = resolve_user_root(user_id)
    ws_dir = user_root / wid
    if not ws_dir.exists():
        raise HTTPException(status_code=404, detail="workspace not found")
    if not ws_dir.is_dir():
        raise HTTPException(status_code=400, detail="workspace path is not a directory")

    # Drop persisted display metadata so the deleted id doesn't reappear as a
    # ghost entry if the directory is later recreated without a name.
    meta = _load_workspace_meta(user_root)
    if wid in meta:
        del meta[wid]
        _save_workspace_meta(user_root, meta)

    # Clean persisted oversized tool results so they don't leak after delete.
    # Cloud workspaces own their tool_results subdir under ws_dir, so a single
    # cleanup target is sufficient (no separate bound-root path anymore).
    try:
        # 免除：通过 WebDeps 注入的函数引用获取，不再直接 import engine 内部
        _web_deps = get_web_deps(request)
        _cleanup = (
            getattr(_web_deps, "cleanup_working_dir_fn", None) if _web_deps is not None else None
        )
        if _cleanup is not None:
            await _cleanup(ws_dir)
    except Exception as _err:  # best-effort; never block the delete
        logger.warning("cleanup tool_results failed for %s: %s", ws_dir, _err)

    shutil.rmtree(ws_dir, ignore_errors=True)
    return {"ok": True}
