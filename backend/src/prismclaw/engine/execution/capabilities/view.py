from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from prismclaw.engine.execution.capabilities.catalog import SkillCatalogEntry
from prismclaw.engine.experts.scope import Scope
from prismclaw.infra.config.capability_policy import CapabilityPolicySnapshot
from prismclaw.schema.services.skills import SkillManifest, qualified_id


@dataclass(frozen=True, slots=True)
class SkillSurface:
    by_name: Mapping[str, SkillManifest]
    by_owner: Mapping[str | None, tuple[str, ...]]
    by_qualified_id: Mapping[str, SkillManifest]
    ambiguous_qualified_ids: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class SkillView:
    surface: SkillSurface


def derive_skill_view(
    scope: Scope,
    entries: Iterable[SkillCatalogEntry],
    *,
    policy: CapabilityPolicySnapshot,
) -> SkillView:
    candidates = _candidates(scope, entries, policy)
    base_names = {entry.name for entry in candidates if entry.expert_name is None}
    owners_by_name: dict[str, set[str]] = {}
    for entry in candidates:
        if entry.expert_name is not None and entry.name not in base_names:
            owners_by_name.setdefault(entry.name, set()).add(entry.expert_name)
    ambiguous_names = frozenset(
        name for name, owners in owners_by_name.items() if len(owners) > 1
    )
    # 可见性只有一个来源：本轮专家作用域。所以只有一份 surface，
    # 用户侧（选择器 / 斜杠命令 / chips）与模型侧（检索 / 自主激活）
    # 读的是同一份候选集，不可能再出现两侧不一致。
    return SkillView(surface=_build_surface(candidates, ambiguous_names=ambiguous_names))


def _candidates(
    scope: Scope,
    entries: Iterable[SkillCatalogEntry],
    policy: CapabilityPolicySnapshot,
) -> tuple[SkillCatalogEntry, ...]:
    if scope.kind == "rejected":
        return ()

    candidates: list[SkillCatalogEntry] = []
    for entry in entries:
        state = policy.states.get(("skill", _policy_id(entry)))
        if state is not None and not state.enabled:
            continue
        owner = entry.expert_name
        if owner is not None:
            if owner not in scope.tool_owners:
                continue
            if (
                scope.kind == "expert"
                and not scope.member
                and owner == scope.owner
                and scope.allowlist
                and entry.name not in scope.allowlist
            ):
                continue
        candidates.append(entry)
    candidates.sort(
        key=lambda entry: (
            entry.expert_name is not None,
            entry.name,
            entry.expert_name or "",
        )
    )
    return tuple(candidates)


def _policy_id(entry: SkillCatalogEntry) -> str:
    return qualified_id(entry.expert_name, entry.name)


def _build_surface(
    entries: Iterable[SkillCatalogEntry],
    *,
    ambiguous_names: frozenset[str],
) -> SkillSurface:
    by_name: dict[str, SkillManifest] = {}
    by_qualified_id: dict[str, SkillManifest] = {}
    ambiguous_qualified_ids: set[str] = set()
    for entry in entries:
        qid = qualified_id(entry.expert_name, entry.name)
        previous = by_qualified_id.get(qid)
        if qid in ambiguous_qualified_ids:
            continue
        if previous is not None and previous is not entry.manifest:
            # MCP canonical 名与专家 qualified id 可能同形；冲突后不保留任一
            # manifest，避免 preload 等直接查表消费者绕过显式拒绝。
            ambiguous_qualified_ids.add(qid)
            by_qualified_id.pop(qid, None)
            by_name.pop(qid, None)
            continue
        by_qualified_id[qid] = entry.manifest
        # 跨包同名没有无歧义的裸名；只能走 qualified id，不能按 owner 排序串包。
        if entry.name in ambiguous_names or entry.name in by_name:
            continue
        by_name[entry.name] = entry.manifest
    names_by_owner: dict[str | None, list[str]] = {}
    for entry in entries:
        if entry.name in by_name and by_name[entry.name] is entry.manifest:
            names_by_owner.setdefault(entry.expert_name, []).append(entry.name)
    return SkillSurface(
        by_name=MappingProxyType(by_name),
        by_owner=MappingProxyType(
            {
                owner: tuple(dict.fromkeys(names))
                for owner, names in names_by_owner.items()
            }
        ),
        by_qualified_id=MappingProxyType(by_qualified_id),
        ambiguous_qualified_ids=frozenset(ambiguous_qualified_ids),
    )
