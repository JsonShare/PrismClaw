"""法律案件看板 — HTTP 接口。

只做「鉴权、参数校验、调服务、组装响应」，不含业务判断（模板 §4.1 规则 4）。
设计 §6.1 首批端点 + v9.3 文件管理端点：

    GET    /api/legal/case                      案件列表（看板）
    POST   /api/legal/case                      提交导入第 ③ 步 / 新建空案件
    GET    /api/legal/case/{caseId}             案件聚合详情（含文件事实）
    PATCH  /api/legal/case/{caseId}             案件信息/资料/证据/争点业务写
    POST   /api/legal/case/{caseId}/handoff     分配 R 编号并落 pending 记录（D1）
    POST   /api/legal/case/{caseId}/handoff/{runRecordId}/complete   终态补全（只补一次）
    POST   /api/legal/case/{caseId}/reconcile   导入对账（续传第 ③ 步）
    POST   /api/legal/case/{caseId}/archive     归档/恢复
    GET    /api/legal/case/{caseId}/materials/dirs           目录清单（v9.3 树）
    POST   /api/legal/case/{caseId}/materials/dirs           新建目录（v9.3）
    POST   /api/legal/case/{caseId}/materials/dirs/rename    目录重命名（v9.3）
    POST   /api/legal/case/{caseId}/materials/{mid}/rename   文件重命名（v9.3）
    POST   /api/legal/case/{caseId}/materials/{mid}/move     移动文件（v9.3）

错误语义（§6.1 注）：caseId/业务规则 → 400；不存在 → 404；状态冲突（含
archived 拒写、同 id 已有信封、handoff 终态重复补全、目录/文件名冲突）→ 409。
服务层异常经 `_map_errors` 统一转换——服务层不 import FastAPI，HTTP 状态码只在
本层组装。
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from ..domain.case import (
    CaseValidationError,
    CreateCaseInput,
    ReconcileInput,
    validate_case_id,
)
from ..services import case_service
from ..services.case_service import (
    CaseArchivedError,
    CaseConflictError,
    CaseExistsError,
    CaseNotFound,
    CaseReadOnlyError,
)
from .deps import current_user_id

router = APIRouter(prefix="/legal/case", tags=["legal-case"])

_ARCHIVE_ACTIONS = {"archive", "restore"}


class PatchCaseRequest(BaseModel):
    """PATCH body：`{ patch: {...} }`，字段白名单与校验在 domain（400）。"""

    patch: dict[str, Any]


class ArchiveRequest(BaseModel):
    action: str


class DirCreateRequest(BaseModel):
    """新建目录 body（v9.3）：`path` 相对 `materials/`。"""

    path: str


class MaterialRenameRequest(BaseModel):
    """文件重命名 body（v9.3）：`name` 不含目录分隔符。"""

    name: str


class MaterialMoveRequest(BaseModel):
    """移动文件 body（v9.3）：`dir` 相对 `materials/`，空串 = 根目录。"""

    dir: str = ""


class DirRenameRequest(BaseModel):
    """目录重命名 body（v9.3）：`path` 为现有目录，`name` 为新叶子名。"""

    path: str
    name: str


class HandoffRequest(BaseModel):
    """handoff body（§6.1）：先于 submitHandoff 分配 R 编号（D1）。"""

    task: str
    title: str


class HandoffCompleteRequest(BaseModel):
    """handoff 终态补全 body（§6.1）：只补一次，reason 可省。"""

    status: str
    sessionId: str | None = None
    reason: str | None = None


@contextmanager
def _map_errors() -> Iterator[None]:
    """服务层异常 → HTTP 状态码（400/404/409）。"""
    try:
        yield
    except CaseValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CaseNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (CaseExistsError, CaseArchivedError, CaseReadOnlyError, CaseConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _case_id(raw: str) -> str:
    """路径 caseId 走 domain 校验转 400（`case-<8hex>` 严格子集裁决）。"""
    try:
        return validate_case_id(raw)
    except CaseValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("")
async def list_cases(
    status: Annotated[str | None, Query(description="active | archived，缺省不过滤")] = None,
    q: Annotated[str | None, Query(description="按案件名模糊搜索")] = None,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """案件列表（看板）：扫 user_root 元数据，只认 legal，含 counts 派生（§6.1）。"""
    if status is not None and status not in {"active", "archived"}:
        raise HTTPException(status_code=400, detail="status 须为 active 或 archived")
    items = await asyncio.to_thread(case_service.list_cases, user_id, status, q)
    return {"items": items}


@router.post("")
async def create_case(
    payload: CreateCaseInput,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """提交导入第 ③ 步 / 新建空案件：写元数据为提交标记（§5.1）。

    同 id 已有信封 → 409（前端转续传）；materials[].path 不存在 → 400。
    """
    with _map_errors():
        detail = await asyncio.to_thread(case_service.create_case, user_id, payload)
    return {"case": detail}


@router.get("/{case_id}")
async def get_case(case_id: str, user_id: str = Depends(current_user_id)) -> dict[str, Any]:
    """案件聚合详情：元数据 + materials 文件事实（size/mtime/exists 现算）+ derived。"""
    cid = _case_id(case_id)
    with _map_errors():
        detail = await asyncio.to_thread(case_service.get_case, user_id, cid)
    return {"case": detail}


@router.patch("/{case_id}")
async def patch_case(
    case_id: str,
    payload: PatchCaseRequest,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """案件业务写：按字段整体替换（不做 JSON Patch）；archived → 409（§6.1）。"""
    cid = _case_id(case_id)
    with _map_errors():
        detail = await asyncio.to_thread(case_service.patch_case, user_id, cid, payload.patch)
    return {"case": detail}


@router.post("/{case_id}/handoff")
async def create_handoff(
    case_id: str,
    payload: HandoffRequest,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """分配 R 编号并落 pending handoff 记录——**submitHandoff 之前调用**（§6.1/D1）。"""
    cid = _case_id(case_id)
    with _map_errors():
        rid = await asyncio.to_thread(
            case_service.record_handoff, user_id, cid, payload.task, payload.title
        )
    return {"runRecordId": rid}


@router.post("/{case_id}/handoff/{run_record_id}/complete")
async def complete_handoff(
    case_id: str,
    run_record_id: str,
    payload: HandoffCompleteRequest,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """终态补全（onComplete / accepted=false 时调用）：只补一次，重复补全 → 409（§6.1）。"""
    cid = _case_id(case_id)
    with _map_errors():
        detail = await asyncio.to_thread(
            case_service.complete_handoff,
            user_id,
            cid,
            run_record_id,
            payload.sessionId,
            payload.status,
            payload.reason,
        )
    return {"case": detail}


@router.post("/{case_id}/reconcile")
async def reconcile_case(
    case_id: str,
    payload: ReconcileInput,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """导入对账（续传第 ③ 步）：实际树 vs 已登记 path 差集补登记（§5.1）。"""
    cid = _case_id(case_id)
    with _map_errors():
        return await asyncio.to_thread(case_service.reconcile_case, user_id, cid, payload)


@router.post("/{case_id}/archive")
async def archive_case(
    case_id: str,
    payload: ArchiveRequest,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """归档 / 恢复（§6.1、§5.5）：归档后 legal 写接口一律 409。"""
    cid = _case_id(case_id)
    if payload.action not in _ARCHIVE_ACTIONS:
        raise HTTPException(status_code=400, detail="action 须为 archive / restore")
    with _map_errors():
        detail = await asyncio.to_thread(case_service.archive_case, user_id, cid, payload.action)
    return {"case": detail}


# ── 文件管理（v9.3 目录树；目录权威在 fs，见 services 文件管理段） ──


@router.get("/{case_id}/materials/dirs")
async def list_material_dirs(
    case_id: str, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    """目录清单（递归、相对 materials/、排序）：树的唯一数据源。"""
    cid = _case_id(case_id)
    with _map_errors():
        dirs = await asyncio.to_thread(case_service.list_material_dirs, user_id, cid)
    return {"dirs": dirs}


@router.post("/{case_id}/materials/dirs")
async def create_material_dir(
    case_id: str,
    payload: DirCreateRequest,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """新建目录：同路径已存在 → 409；返回最新目录清单。"""
    cid = _case_id(case_id)
    with _map_errors():
        dirs = await asyncio.to_thread(case_service.create_material_dir, user_id, cid, payload.path)
    return {"dirs": dirs}


@router.post("/{case_id}/materials/dirs/rename")
async def rename_material_dir(
    case_id: str,
    payload: DirRenameRequest,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """目录重命名（叶子名）：物理改名 + 目录下登记 path 同步；冲突 → 409。

    **注册顺序须在 `/{case_id}/materials/{material_id}/rename` 之前**——两者同为
    三段路径，Starlette 按注册顺序匹配，否则 `dirs` 会被当作 material_id。
    """
    cid = _case_id(case_id)
    with _map_errors():
        dirs = await asyncio.to_thread(
            case_service.rename_material_dir, user_id, cid, payload.path, payload.name
        )
    return {"dirs": dirs}


@router.post("/{case_id}/materials/{material_id}/rename")
async def rename_material(
    case_id: str,
    material_id: str,
    payload: MaterialRenameRequest,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """文件重命名：物理改名 + path/folder 同步；磁盘缺失/同名 → 409。"""
    cid = _case_id(case_id)
    with _map_errors():
        detail = await asyncio.to_thread(
            case_service.rename_material_file, user_id, cid, material_id, payload.name
        )
    return {"case": detail}


@router.post("/{case_id}/materials/{material_id}/move")
async def move_material(
    case_id: str,
    material_id: str,
    payload: MaterialMoveRequest,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """移动文件到目录（`dir` 空串 = 根）：物理移动 + path/folder 同步。"""
    cid = _case_id(case_id)
    with _map_errors():
        detail = await asyncio.to_thread(
            case_service.move_material_file, user_id, cid, material_id, payload.dir
        )
    return {"case": detail}
