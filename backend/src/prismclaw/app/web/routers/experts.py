"""Read-only expert catalog and session expert selection routes."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Literal, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web.deps import get_web_deps
from prismclaw.app.web.websocket.websocket import broadcast_to_user
from prismclaw.engine.experts.avatar import expert_avatar_url, member_avatar_url
from prismclaw.engine.experts.codes import ExpertError, ExpertErrorCode
from prismclaw.engine.experts.loading.load_result import ExpertPackage
from prismclaw.engine.experts.manifest.expert_schema import (
    ExpertLocalizedText,
    ExpertPackageManifest,
)
from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
from prismclaw.engine.experts.selection import select_session_expert
from prismclaw.engine.services.expert_suggest import ExpertSuggestService, SuggestCatalogEntry
from prismclaw.schema.storage.storage_types import SessionStore

logger = logging.getLogger(__name__)

experts_router = APIRouter(tags=["experts"])

_ERROR_STATUSES = {
    ExpertErrorCode.EXPERT_NOT_FOUND: 404,
    ExpertErrorCode.EXPERT_UNAVAILABLE: 409,
    ExpertErrorCode.SKILL_SELECTION_LIMIT: 400,
}


class ExpertStateResponse(BaseModel):
    expert_id: str | None
    source: str | None
    selected_skill_ids: list[str]
    # 不可用原因码（如 EXPERT_UNAVAILABLE / EXPERT_NOT_FOUND）；可用时为 None。
    unavailable_reason: str | None = None


class SelectExpertRequest(BaseModel):
    expert_id: str


class SuggestExpertsRequest(BaseModel):
    """输入期专家推荐请求：只带当前输入文本，不携带会话状态。"""

    text: str = Field(default="", max_length=4000)


class SuggestedExpertResponse(BaseModel):
    """输入期推荐行的一个候选（展示字段与 /experts 详情同源）。"""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    display_name: ExpertLocalizedText = Field(alias="displayName")
    profession: ExpertLocalizedText
    avatar_url: str = Field(alias="avatarUrl")


class SuggestExpertsResponse(BaseModel):
    experts: list[SuggestedExpertResponse]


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


async def verify_session_owner(session_store: SessionStore, session_id: str, user_id: str) -> None:
    tree = await session_store.load(session_id)
    if tree is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if not tree.header.session_key.startswith(f"web:{user_id}:"):
        raise HTTPException(status_code=403, detail="Access denied")


def get_expert_registry(request: Request) -> ExpertRegistry:
    expert = get_web_deps(request).runner_deps.expert
    builtin = expert.expert_registry
    if builtin is None:
        raise RuntimeError("expert registry is not configured")
    return builtin


def _find_expert(request: Request, expert_id: str) -> ExpertPackage:
    builtin = get_expert_registry(request)
    expert = builtin.get(expert_id)
    if expert is None:
        listed = builtin.issue_for(expert_id) is not None
        code = ExpertErrorCode.EXPERT_UNAVAILABLE if listed else ExpertErrorCode.EXPERT_NOT_FOUND
        message = (
            "Expert is listed but unavailable."
            if listed
            else f"Expert {expert_id!r} is not deployed."
        )
        raise_expert_http_error(ExpertError(code, message, {"expert_id": expert_id}))
    return expert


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


def _members(expert: ExpertPackage, manifest: ExpertPackageManifest) -> list[ExpertMemberResponse]:
    return [
        ExpertMemberResponse(
            id=member.id,
            display_name=member.display_name,
            profession=member.profession,
            role=member.role,
            avatar_url=member_avatar_url(expert, member),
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
        ability_categories=_ability_categories(expert),
        category_id=manifest.category_id,
        category_name=manifest.category_name,
        avatar_url=expert_avatar_url(expert, manifest),
        members=_members(expert, manifest),
        quick_prompts=manifest.quick_prompts or [],
    )


@experts_router.get("/experts", response_model=list[ExpertSummaryResponse])
async def list_experts(
    request: Request,
    user_id: str = Depends(get_current_user),
) -> list[ExpertSummaryResponse]:
    _ = user_id
    builtin = get_expert_registry(request)
    rows = []
    for expert in sorted(builtin.list_experts(), key=lambda item: item.name):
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
    # URL 已带 ``?v=<mtime>`` 版本号（见 ``expert_avatar_url``），换图会换 URL，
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
    builtin = get_expert_registry(request)
    try:
        state = await select_session_expert(
            session_id,
            expert_id,
            session_store=deps.session_store,
            expert_registry=builtin,
        )
    except ExpertError as exc:
        raise_expert_http_error(exc)
    await broadcast_to_user(
        request.app, user_id, "expert.state_changed", {"session_id": session_id}
    )
    return ExpertStateResponse.model_validate(state)


@experts_router.post("/sessions/{session_id}/expert", response_model=ExpertStateResponse)
async def select_expert(
    session_id: str,
    payload: SelectExpertRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> ExpertStateResponse:
    return await _select_expert(request, session_id, payload.expert_id, user_id)


@experts_router.delete("/sessions/{session_id}/expert", response_model=ExpertStateResponse)
async def cancel_expert(
    session_id: str,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> ExpertStateResponse:
    return await _select_expert(request, session_id, None, user_id)


def _localized_zh(value: ExpertLocalizedText | str) -> str:
    return value if isinstance(value, str) else value.zh


def _suggest_entry(expert: ExpertPackage, manifest: ExpertPackageManifest) -> SuggestCatalogEntry:
    return SuggestCatalogEntry(
        id=expert.name,
        name=manifest.display_name.zh,
        category=manifest.category_name,
        profession=manifest.profession.zh,
        description=_localized_zh(manifest.display_description),
    )


def _suggest_catalog(
    builtin: ExpertRegistry,
) -> tuple[list[SuggestCatalogEntry], dict[str, SuggestedExpertResponse]]:
    entries: list[SuggestCatalogEntry] = []
    candidates: dict[str, SuggestedExpertResponse] = {}
    for expert in sorted(builtin.list_experts(), key=lambda item: item.name):
        try:
            manifest = _expert_manifest(expert)
        except HTTPException:
            # 展示清单损坏的包不参与推荐，但不影响其余专家（fail-open）。
            logger.warning("expert_suggest: skip expert %s without valid manifest", expert.name)
            continue
        entries.append(_suggest_entry(expert, manifest))
        candidates[expert.name] = SuggestedExpertResponse(
            id=expert.name,
            display_name=manifest.display_name,
            profession=manifest.profession,
            avatar_url=expert_avatar_url(expert, manifest),
        )
    return entries, candidates


@experts_router.post("/experts/suggest", response_model=SuggestExpertsResponse)
async def suggest_experts(
    payload: SuggestExpertsRequest,
    request: Request,
    user_id: str = Depends(get_current_user),
) -> SuggestExpertsResponse:
    """输入期专家推荐（独立链路）：按当前输入文本返回 1-3 个最匹配专家包。

    不读写会话状态、不推 WS、不进入 agent 主循环；无可用 LLM 配置、目录为空、
    模型输出不合法或超时一律返回空候选（fail-open），前端不展示推荐行即可。
    """
    _ = user_id
    text = (payload.text or "").strip()
    if not text:
        return SuggestExpertsResponse(experts=[])
    llm_client = getattr(get_web_deps(request), "llm_client", None)
    if llm_client is None:
        return SuggestExpertsResponse(experts=[])
    entries, candidates = _suggest_catalog(get_expert_registry(request))
    if not entries:
        return SuggestExpertsResponse(experts=[])
    ids = await ExpertSuggestService(llm_client).suggest(text, entries)
    return SuggestExpertsResponse(experts=[candidates[i] for i in ids if i in candidates])
