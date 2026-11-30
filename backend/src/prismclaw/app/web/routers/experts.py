"""Read-only expert catalog and session expert selection routes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web.deps import get_web_deps
from prismclaw.app.web.websocket.websocket import broadcast_to_user
from prismclaw.engine.experts.codes import ExpertError, ExpertErrorCode
from prismclaw.engine.experts.loading.load_result import ExpertPackage
from prismclaw.engine.experts.manifest.expert_schema import (
    ExpertLocalizedText,
    ExpertMember,
    ExpertPackageManifest,
)
from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
from prismclaw.engine.experts.selection import select_session_expert
from prismclaw.infra.config.capability_policy import CapabilityPolicyRegistry
from prismclaw.schema.storage.storage_types import SessionStore

experts_router = APIRouter(tags=["experts"])

_ERROR_STATUSES = {
    ExpertErrorCode.EXPERT_NOT_FOUND: 404,
    ExpertErrorCode.EXPERT_UNAVAILABLE: 409,
    ExpertErrorCode.MODULE_DISABLED: 409,
    ExpertErrorCode.SKILL_SELECTION_LIMIT: 400,
}


class ExpertStateResponse(BaseModel):
    expert_id: str | None
    source: str | None
    selected_skill_ids: list[str]
    # 不可用原因码（EXPERT_UNAVAILABLE / MODULE_DISABLED）；可用时为 None。
    unavailable_reason: str | None = None


class SelectExpertRequest(BaseModel):
    expert_id: str


class ExpertMemberResponse(BaseModel):
    """专家团成员：展示层只给名字、头衔、角色与头像 URL。"""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    display_name: ExpertLocalizedText = Field(alias="displayName")
    profession: ExpertLocalizedText
    role: Literal["lead", "member"]
    # 与专家头像同一套约定：只给 URL，包内相对路径不出服务端。
    avatar_url: str = Field(alias="avatarUrl")


class ExpertSummaryResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    expert_type: Literal["agent", "team"] = Field(alias="expertType")
    display_name: ExpertLocalizedText = Field(alias="displayName")
    profession: ExpertLocalizedText
    description: str | ExpertLocalizedText
    license: str | None = None
    ability_categories: list[str]
    category_id: str
    category_name: str
    # 头像的**唯一交付形式**：由本服务提供的 URL，前端只负责附加鉴权参数。
    # 不下发包内相对路径（avatars/expert.png）——那会让前端把相对路径当站点路径
    # 请求，命中 SPA 兜底返回 HTML，头像永远破图。
    avatar_url: str = Field(alias="avatarUrl")
    members: list[ExpertMemberResponse]
    # 详情弹窗的「专家帮你做 / 团队帮你做」：manifest 强制 3 条。
    quick_prompts: list[ExpertLocalizedText] = Field(alias="quickPrompts")


def raise_expert_http_error(exc: ExpertError) -> NoReturn:
    status = _ERROR_STATUSES.get(exc.code, 400)
    detail = dict(exc.detail or {})
    detail.update({"code": str(exc.code), "message": exc.message, "reason": exc.message})
    raise HTTPException(status_code=status, detail=detail) from exc


async def verify_session_owner(
    session_store: SessionStore, session_id: str, user_id: str
) -> None:
    tree = await session_store.load(session_id)
    if tree is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if not tree.header.session_key.startswith(f"web:{user_id}:"):
        raise HTTPException(status_code=403, detail="Access denied")


def get_expert_registries(request: Request) -> tuple[ExpertRegistry, CapabilityPolicyRegistry]:
    expert = get_web_deps(request).runner_deps.expert
    builtin = expert.expert_registry
    states = expert.capability_policy_registry
    if builtin is None or states is None:
        raise RuntimeError("expert registries are not configured")
    return builtin, states


def _find_expert(request: Request, expert_id: str) -> ExpertPackage:
    builtin, _states = get_expert_registries(request)
    expert = builtin.get(expert_id)
    if expert is None:
        listed = builtin.issue_for(expert_id) is not None
        code = (
            ExpertErrorCode.EXPERT_UNAVAILABLE
            if listed
            else ExpertErrorCode.EXPERT_NOT_FOUND
        )
        message = (
            "Expert is listed but unavailable."
            if listed
            else f"Expert {expert_id!r} is not deployed."
        )
        raise_expert_http_error(ExpertError(code, message, {"expert_id": expert_id}))
    return expert


def _check_expert_enabled(request: Request, expert: ExpertPackage) -> None:
    _builtin, states = get_expert_registries(request)
    manifest = expert.manifest
    kind = "team" if manifest is not None and manifest.expert_type == "team" else "expert"
    if not states.is_enabled(kind, expert.name):
        raise_expert_http_error(
            ExpertError(
                ExpertErrorCode.MODULE_DISABLED,
                f"Expert {expert.name!r} is disabled.",
                {"expert_id": expert.name},
            )
        )


def _expert_manifest(expert: ExpertPackage) -> ExpertPackageManifest:
    root = expert.root_path or Path(expert.path)
    path = root / ".plugin" / "plugin.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return ExpertPackageManifest.model_validate(raw)
    except Exception:
        raise_expert_http_error(
            ExpertError(
                ExpertErrorCode.EXPERT_UNAVAILABLE,
                "Expert display manifest is unavailable.",
                {"expert_id": expert.name},
            )
        )


def _avatar_url(expert: ExpertPackage, url: str, relative_path: str) -> str:
    """头像 URL + 文件 mtime 版本号。

    头像文件可被替换，URL 不带版本会让浏览器继续用旧图（曾出现专家团换图后
    仍显示旧头像）；带版本号后即可放心长缓存。文件缺失时不附加版本号 ——
    请求本就 404，无需区分版本。
    """
    root = (expert.root_path or Path(expert.path)).resolve()
    try:
        stamp = int((root / relative_path).stat().st_mtime_ns)
    except OSError:
        return url
    return f"{url}?v={stamp}"


def _expert_avatar_url(expert: ExpertPackage, manifest: ExpertPackageManifest) -> str:
    """专家头像 URL —— 头像资源的唯一定位方式。

    相对路径（``avatars/expert.png``）在前端无法直接请求：同源相对路径会落到
    站点根，被 SPA 兜底成 index.html。因此展示层一律只传 URL，由前端按既有
    ``?_token=`` 约定附加鉴权（``<img>`` 无法携带 Authorization 头）。
    """
    return _avatar_url(expert, f"/api/experts/{expert.name}/avatar", manifest.avatar)


def _ability_categories(expert: ExpertPackage) -> list[str]:
    categories: list[str] = []
    seen: set[str] = set()
    for skill in expert.skills:
        if skill.name.endswith("-playbook"):
            continue
        category = (skill.category or "").strip()
        if not category or category in seen:
            continue
        seen.add(category)
        categories.append(category)
    return categories


def _member_avatar_url(expert: ExpertPackage, member: ExpertMember) -> str:
    """成员头像 URL：与专家头像同一路由族与版本号规则。

    成员头像在包内是独立文件，路径由 manifest 的 ``members[].avatar`` 决定，
    不做文件名猜测。
    """
    url = f"/api/experts/{expert.name}/members/{member.id}/avatar"
    return _avatar_url(expert, url, member.avatar)


def _members(expert: ExpertPackage, manifest: ExpertPackageManifest) -> list[ExpertMemberResponse]:
    return [
        ExpertMemberResponse(
            id=member.id,
            display_name=member.display_name,
            profession=member.profession,
            role=member.role,
            avatar_url=_member_avatar_url(expert, member),
        )
        for member in (manifest.members or [])
    ]


def _summary(expert: ExpertPackage, manifest: ExpertPackageManifest) -> ExpertSummaryResponse:
    return ExpertSummaryResponse(
        id=expert.name,
        expert_type=manifest.expert_type,
        display_name=manifest.display_name,
        profession=manifest.profession,
        description=manifest.display_description,
        license=manifest.license,
        ability_categories=_ability_categories(expert),
        category_id=manifest.category_id,
        category_name=manifest.category_name,
        avatar_url=_expert_avatar_url(expert, manifest),
        members=_members(expert, manifest),
        quick_prompts=manifest.quick_prompts or [],
    )


@experts_router.get("/experts", response_model=list[ExpertSummaryResponse])
async def list_experts(
    request: Request,
    user_id: str = Depends(get_current_user),
) -> list[ExpertSummaryResponse]:
    _ = user_id
    builtin, states = get_expert_registries(request)
    rows = []
    for expert in sorted(builtin.list_experts(), key=lambda item: item.name):
        manifest = expert.manifest
        kind = (
            "team"
            if manifest is not None and manifest.expert_type == "team"
            else "expert"
        )
        if not states.is_enabled(kind, expert.name):
            continue
        rows.append(_summary(expert, _expert_manifest(expert)))
    return rows


@experts_router.get("/experts/{expert_id}", response_model=ExpertSummaryResponse)
async def get_expert(
    expert_id: str,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> ExpertSummaryResponse:
    _ = user_id
    expert = _find_expert(request, expert_id)
    _check_expert_enabled(request, expert)
    return _summary(expert, _expert_manifest(expert))


@experts_router.get("/experts/{expert_id}/avatar")
async def get_expert_avatar(
    expert_id: str,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> FileResponse:
    """返回专家头像（``manifest.avatar`` 指向的包内文件）。

    这是专家头像的**唯一读取入口**：路径完全由 manifest 决定，不在包内做
    文件名猜测（旧的 ``.plugin/icon.*`` 约定在所有包中都不存在）。鉴权走
    ``get_current_user``，它同时接受 ``Authorization`` 与 ``_token`` 查询参数，
    因此 ``<img src="...?_token=...">`` 可直接使用。
    """
    _ = user_id
    expert = _find_expert(request, expert_id)
    manifest = _expert_manifest(expert)
    root = (expert.root_path or Path(expert.path)).resolve()
    avatar = (root / manifest.avatar).resolve()
    try:
        avatar.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=404, detail="avatar not found") from None
    if not avatar.is_file():
        raise HTTPException(status_code=404, detail="avatar not found")
    # URL 已带 ``?v=<mtime>`` 版本号（见 ``_expert_avatar_url``），换图会换 URL，
    # 因此可安全长缓存；浏览器不会在换图后继续用旧图。
    return FileResponse(avatar, headers={"Cache-Control": "public, max-age=86400"})


@experts_router.get("/experts/{expert_id}/members/{member_id}/avatar")
async def get_expert_member_avatar(
    expert_id: str,
    member_id: str,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> FileResponse:
    """返回专家团成员头像；路径来自 ``members[].avatar``，成员不存在时 404。"""
    _ = user_id
    expert = _find_expert(request, expert_id)
    manifest = _expert_manifest(expert)
    member = next((m for m in (manifest.members or []) if m.id == member_id), None)
    if member is None:
        raise HTTPException(status_code=404, detail="member not found")
    root = (expert.root_path or Path(expert.path)).resolve()
    avatar = (root / member.avatar).resolve()
    try:
        avatar.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=404, detail="avatar not found") from None
    if not avatar.is_file():
        raise HTTPException(status_code=404, detail="avatar not found")
    return FileResponse(avatar, headers={"Cache-Control": "public, max-age=86400"})


async def _select_expert(
    request: Request,
    session_id: str,
    expert_id: str | None,
    user_id: str,
) -> ExpertStateResponse:
    deps = get_web_deps(request)
    await verify_session_owner(deps.session_store, session_id, user_id)
    builtin, states = get_expert_registries(request)
    try:
        state = await select_session_expert(
            session_id,
            expert_id,
            session_store=deps.session_store,
            expert_registry=builtin,
            capability_policy_registry=states,
        )
    except ExpertError as exc:
        raise_expert_http_error(exc)
    await broadcast_to_user(
        request.app, user_id, "expert.state_changed", {"session_id": session_id}
    )
    return ExpertStateResponse.model_validate(state)


@experts_router.post(
    "/sessions/{session_id}/expert", response_model=ExpertStateResponse
)
async def select_expert(
    session_id: str,
    payload: SelectExpertRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> ExpertStateResponse:
    return await _select_expert(request, session_id, payload.expert_id, user_id)


@experts_router.delete(
    "/sessions/{session_id}/expert", response_model=ExpertStateResponse
)
async def cancel_expert(
    session_id: str,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> ExpertStateResponse:
    return await _select_expert(request, session_id, None, user_id)
