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
    manifest = view.surface.by_name.get(ref)
    if manifest is None:
        return None, f"skill_not_in_scope:{ref}"
    return manifest, ""


def resolve_designated_in_scope(
    view: SkillView,
    catalog: RuntimeCatalog,
    ref: str,
) -> tuple[SkillManifest | None, str]:
    """将用户卡片 qualified id 精确映射到当前作用域内的同一技能。"""
    # MCP canonical 名与专家 qualified id 同形且指向不同 manifest 时，
    # 用户引用没有来源信息，必须拒绝，不能按字典覆盖顺序串用身份。
    if ref in view.surface.ambiguous_qualified_ids:
        return None, f"skill_name_conflict:{ref}"
    # 无冲突时先查完整调用名，未命中才把冒号解释为专家 qualified id。
    direct = view.surface.by_name.get(ref)
    if direct is not None:
        return direct, ""
    if ":" not in ref:
        return None, f"skill_not_in_scope:{ref}"
    owner, name = ref.split(":", 1)
    entry = next(
        (
            candidate
            for candidate in catalog.list_skill_entries()
            if candidate.expert_name == owner and candidate.name == name
        ),
        None,
    )
    if entry is None:
        return None, f"skill_not_in_scope:{ref}"
    manifest = view.surface.by_qualified_id.get(ref)
    # 不能仅去前缀：base 或其他包同名时，必须拒绝串用别的 manifest。
    if manifest is not entry.manifest:
        return None, f"skill_not_in_scope:{ref}"
    return manifest, ""


def resolve_preload_in_scope(
    view: SkillView, ref: str, *, owner: str | None
) -> SkillManifest | None:
    if owner:
        own = view.surface.by_qualified_id.get(qualified_id(owner, ref))
        if own is not None:
            return own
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
    manifest = view.surface.by_name.get(invocation.skill_name)
    if manifest is None:
        return ()
    return collect_contracts([manifest.delivery_contract])
