from __future__ import annotations

from typing import TYPE_CHECKING

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
from prismclaw.engine.execution.capabilities.view import SkillView
from prismclaw.schema.agent.task_types import DeliveryContract
from prismclaw.schema.services.skills import (
    SkillInvocationState,
    SkillManifest,
    qualified_id,
)

if TYPE_CHECKING:
    # 仅用于类型：_turn_helpers 在模块级 import 本文件，运行时反向 import 会成环。
    from prismclaw.engine.execution.query._turn_helpers import SkillAutoActivation
    from prismclaw.engine.toolkit.document_review.profile import (
        ReviewBindingError,
        ReviewProfileError,
    )


def resolved_manifest_qid(manifest: SkillManifest, owner: str | None = None) -> str:
    """与 SkillRuntime 实际激活身份使用同一 owner 回退规则。"""
    from prismclaw.engine.execution.skills.expert_utils import _resolve_expert_name

    resolved_owner = owner or _resolve_expert_name(manifest)
    return qualified_id(resolved_owner, manifest.name)


def resolved_skill_qid(entry: SkillCatalogEntry) -> str:
    return resolved_manifest_qid(entry.manifest, entry.expert_name)


class SkillActivationError(ValueError):
    def __init__(self, error_code: str) -> None:
        self.error_code = error_code
        super().__init__(error_code)


def review_activation_error_code(
    exc: ReviewProfileError | ReviewBindingError,
) -> str:
    """显式、手势和运行中激活共用同一套审阅绑定错误码。"""
    from prismclaw.engine.toolkit.document_review.profile import ReviewBindingError

    if isinstance(exc, ReviewBindingError):
        return exc.code
    return f"invalid_review_profile:{exc}"


def resolve_in_scope(
    view: SkillView,
    ref: str,
) -> tuple[SkillManifest | None, str]:
    if ref in view.surface.ambiguous_qualified_ids:
        return None, f"skill_name_conflict:{ref}"
    manifest = view.surface.by_name.get(ref)
    if manifest is None:
        return None, f"skill_not_in_scope:{ref}"
    return manifest, ""


def resolve_designated_in_scope(
    view: SkillView,
    ref: str,
) -> tuple[SkillManifest | None, str]:
    """解析用户显式选择；裸名遵守唯一/base 优先，qualified id 精确到 owner。"""
    if ref in view.surface.ambiguous_qualified_ids:
        return None, f"skill_name_conflict:{ref}"
    direct = view.surface.by_name.get(ref)
    if direct is not None:
        return direct, ""
    if ":" not in ref:
        return None, f"skill_not_in_scope:{ref}"
    manifest = view.surface.by_qualified_id.get(ref)
    if manifest is None:
        return None, f"skill_not_in_scope:{ref}"
    return manifest, ""


def resolve_preload_in_scope(
    view: SkillView, ref: str, *, owner: str | None
) -> SkillManifest | None:
    qid = qualified_id(owner, ref)
    if qid in view.surface.ambiguous_qualified_ids:
        return None
    if owner:
        # 专家只解析自己的预加载技能，禁止同名跨包回退。
        return view.surface.by_qualified_id.get(qid)
    return view.surface.by_name.get(ref)


def entry_for_manifest(
    catalog: RuntimeCatalog,
    manifest: SkillManifest,
) -> SkillCatalogEntry:
    return next(entry for entry in catalog.list_skill_entries() if entry.manifest is manifest)


def active_manifests(
    view: SkillView,
    invocation: SkillInvocationState | None,
) -> list[tuple[str, SkillManifest]]:
    if invocation is None or not invocation.is_active:
        return []
    result: list[tuple[str, SkillManifest]] = []
    for identity in invocation.identities:
        qid = identity.qualified_name
        manifest = view.surface.by_qualified_id.get(qid)
        if manifest is None and identity.expert_name is None:
            manifest = view.surface.by_name.get(identity.name)
            if manifest is not None:
                qid = resolved_manifest_qid(manifest)
        if manifest is not None:
            result.append((qid, manifest))
    return result


def review_contract_for_manifests(
    manifests: list[tuple[str, SkillManifest]],
    *,
    existing: DeliveryContract | None = None,
    incoming_qids: frozenset[str] | None = None,
) -> DeliveryContract | None:
    """整批解析唯一审阅绑定；只有本轮新激活 qid 会重读并比较 profile。

    ``incoming_qids=None`` 表示 ``manifests`` 全部属于本批新增激活。恢复/续跑
    传入当前 active 与新增集合时，既有 qid 不重读专家文件，持久契约保持权威。
    """
    from prismclaw.engine.toolkit.document_review.profile import (
        ReviewBindingError,
        contract_for_skill,
        profile_path,
    )

    unique = {skill_ref: manifest for skill_ref, manifest in manifests}
    if existing is not None:
        other_reviews = [
            skill_ref
            for skill_ref, manifest in unique.items()
            if skill_ref != existing.name
            and (incoming_qids is None or skill_ref in incoming_qids)
            and profile_path(manifest.file_path).is_file()
        ]
        if other_reviews:
            raise ReviewBindingError(
                f"当前 task 已绑定 {existing.name}，不能同时激活或改绑: "
                + ", ".join(sorted(other_reviews)),
                code="review_engine_binding_immutable",
            )
        same_manifest = unique.get(existing.name)
        is_incoming = incoming_qids is None or existing.name in incoming_qids
        if same_manifest is not None and is_incoming and contract_for_skill(
            same_manifest, skill_ref=existing.name
        ) != existing:
            raise ReviewBindingError(
                f"当前 task 已绑定 {existing.name} 的不可变 profile；"
                "同一 qualified skill 的 profile 已变化，不能在原 task 中改绑",
                code="review_engine_binding_immutable",
            )
        return existing
    candidates = [
        (skill_ref, manifest)
        for skill_ref, manifest in unique.items()
        if profile_path(manifest.file_path).is_file()
    ]
    if len(candidates) > 1:
        raise ReviewBindingError(
            "同一 task 不能同时激活多个文档审阅引擎: "
            + ", ".join(skill_ref for skill_ref, _ in candidates)
        )
    if not candidates:
        return existing
    skill_ref, manifest = candidates[0]
    return contract_for_skill(manifest, skill_ref=skill_ref)


def review_contract_for_auto_activation(
    view: SkillView,
    activation: SkillAutoActivation | None,
    *,
    existing: DeliveryContract | None = None,
    current_invocation: SkillInvocationState | None = None,
) -> DeliveryContract | None:
    """显式斜杠/手势激活可建立绑定；模糊搜索命中不形成交付义务。"""
    current = active_manifests(view, current_invocation)
    if activation is None:
        return review_contract_for_manifests(
            current, existing=existing, incoming_qids=frozenset()
        )
    invocation = activation.artifact.skill_invocation
    if invocation is None or invocation.source != "user" or activation.resolved_entry is None:
        return review_contract_for_manifests(
            current, existing=existing, incoming_qids=frozenset()
        )
    resolved_entry = activation.resolved_entry
    manifest = resolved_entry.manifest
    skill_ref = resolved_skill_qid(resolved_entry)
    return review_contract_for_manifests(
        [*current, (skill_ref, manifest)],
        existing=existing,
        incoming_qids=frozenset({skill_ref}),
    )
