from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
from prismclaw.engine.execution.capabilities.view import SkillView
from prismclaw.schema.services.skills import SkillManifest, qualified_id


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
