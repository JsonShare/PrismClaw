from __future__ import annotations

from typing import TYPE_CHECKING

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
from prismclaw.engine.execution.capabilities.view import SkillView
from prismclaw.engine.execution.delivery.contracts import collect_contracts
from prismclaw.schema.services.skills import SkillManifest, qualified_id

if TYPE_CHECKING:
    # 仅用于类型：_turn_helpers 在模块级 import 本文件，运行时反向 import 会成环。
    from prismclaw.engine.execution.query._turn_helpers import SkillAutoActivation


class SkillActivationError(ValueError):
    def __init__(self, error_code: str) -> None:
        self.error_code = error_code
        super().__init__(error_code)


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
        # An active expert package must resolve its own preloads.  Never fall
        # back to a same-named skill from another package in the visible scope.
        return view.surface.by_qualified_id.get(qid)
    return view.surface.by_name.get(ref)


def entry_for_manifest(
    catalog: RuntimeCatalog,
    manifest: SkillManifest,
) -> SkillCatalogEntry:
    return next(entry for entry in catalog.list_skill_entries() if entry.manifest is manifest)


def contracts_for_auto_activation(
    view: SkillView,
    activation: SkillAutoActivation | None,
) -> tuple[str, ...]:
    """自动激活结果 → 本轮交付契约。

    手势（``source="user"``）等同于用户显式选择该技能，交付契约必须与
    ``designated_skills`` 同等收集；否则 ``/review`` 这类入口技能激活了却拿不到
    契约，终态门禁与 outbox 独占写整条失效。

    搜索命中（``source="system"``）是模糊匹配，不把交付承诺强加给一次关键词
    命中，返回 ``()``：该轮按普通 run 处理。

    未知契约名照旧抛 ``UnknownDeliveryContractError``——由调用方转成启动即失败，
    不做静默降级。
    """
    if activation is None:
        return ()
    invocation = activation.artifact.skill_invocation
    if invocation is None or invocation.source != "user":
        return ()
    resolved_entry = activation.resolved_entry
    if resolved_entry is None:
        return ()
    return collect_contracts([resolved_entry.manifest.delivery_contract])
