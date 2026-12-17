from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
    SkillCatalogEntry,
    ToolCatalogEntry,
)
from prismclaw.engine.toolkit.registry.governance import ResolvedToolSet
from prismclaw.schema.services.skills import qualified_id

if TYPE_CHECKING:
    from prismclaw.engine.execution.capabilities.view import SkillSurface

_QUERY_TOKEN_RE = re.compile(r"[a-z0-9_:+.-]+|[\u4e00-\u9fff]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
RRF_K = 60
_EXCLUDED_TOOL_NAMES = frozenset(
    {
        "tool_search",
        "skill_search",
        "search_experts",
        "recommend_experts",
    }
)


def _tokenize_query(value: str) -> list[str]:
    """分词：ASCII 词原样保留；中文按 2-gram 切分（单字保留），
    否则纯中文 query 会得到空 token 列表。"""
    tokens: list[str] = []
    for raw in _QUERY_TOKEN_RE.findall(value.lower()):
        if _CJK_RE.fullmatch(raw):
            if len(raw) == 1:
                tokens.append(raw)
            else:
                tokens.extend(raw[i : i + 2] for i in range(len(raw) - 1))
        elif raw:
            tokens.append(raw)
    return tokens


def _score_text(query_tokens: list[str], *parts: str) -> int:
    if not query_tokens:
        return 0
    haystack = " ".join(part.strip().lower() for part in parts if part and part.strip())
    if not haystack:
        return 0
    score = 0
    for token in query_tokens:
        if token in haystack:
            score += 1
        if token == haystack:
            score += 4
        elif haystack.startswith(token):
            score += 2
    return score


@dataclass(frozen=True)
class ToolDiscoveryEntry:
    name: str
    canonical_name: str
    description: str
    tool_class: str
    effect_class: str


@dataclass(frozen=True)
class SkillDiscoveryEntry:
    name: str
    description: str = ""
    expert_name: str | None = None

    @property
    def skill_ref(self) -> str:
        return qualified_id(self.expert_name, self.name)


@dataclass(frozen=True)
class _RankedCandidate[T]:
    ref: str
    entry: T
    score: int
    exact: bool = False


def _distinct_queries(query_zh: str, query_en: str) -> tuple[str, ...]:
    if query_zh.strip().lower() == query_en.strip().lower():
        return (query_zh,)
    return query_zh, query_en


def _fuse_rankings[T](
    rankings: list[list[_RankedCandidate[T]]],
    *,
    limit: int,
) -> list[T]:
    """Merge complete result lists with reciprocal rank fusion."""
    fused: dict[str, float] = {}
    exact: set[str] = set()
    candidates: dict[str, _RankedCandidate[T]] = {}
    for ranking in rankings:
        for rank, candidate in enumerate(ranking, start=1):
            fused[candidate.ref] = fused.get(candidate.ref, 0.0) + 1.0 / (RRF_K + rank)
            if candidate.exact:
                exact.add(candidate.ref)
            candidates.setdefault(candidate.ref, candidate)
    ordered = sorted(
        candidates.values(),
        key=lambda c: (c.ref not in exact, -fused[c.ref], c.ref),
    )
    return [candidate.entry for candidate in ordered[:limit]]


class ToolDiscoveryRuntime:
    def __init__(self, *, capability_catalog: RuntimeCatalog) -> None:
        self._catalog = capability_catalog

    def search_surface(
        self,
        *,
        resolved_toolset: ResolvedToolSet,
        subagent_depth: int = 0,
    ) -> tuple[list[ToolCatalogEntry], set[str]]:
        entries = self._catalog.list_searchable_tool_entries(
            subagent_depth=subagent_depth,
            resolved_toolset=resolved_toolset,
        )
        return entries, set(resolved_toolset.visible_tools_for_llm)

    def search_bilingual(
        self,
        query_zh: str,
        query_en: str,
        visible_surface: list[ToolCatalogEntry],
        *,
        limit: int = 5,
    ) -> list[ToolDiscoveryEntry]:
        queries = _distinct_queries(query_zh, query_en)
        rankings = [self._rank(query, visible_surface) for query in queries]
        return _fuse_rankings(rankings, limit=limit)

    def _rank(
        self,
        query: str,
        visible_surface: list[ToolCatalogEntry],
    ) -> list[_RankedCandidate[ToolDiscoveryEntry]]:
        tokens = _tokenize_query(query)
        exact_ref = query.strip().lower()
        matches: list[_RankedCandidate[ToolDiscoveryEntry]] = []
        for entry in visible_surface:
            if entry.canonical_name in _EXCLUDED_TOOL_NAMES:
                continue
            score = _score_text(
                tokens,
                entry.llm_name,
                entry.canonical_name,
                entry.description,
            )
            if score <= 0:
                continue
            is_exact = exact_ref == entry.canonical_name.lower()
            result = ToolDiscoveryEntry(
                name=entry.llm_name,
                canonical_name=entry.canonical_name,
                description=entry.description,
                tool_class=entry.tool_class,
                effect_class=entry.effect_class,
            )
            matches.append(
                _RankedCandidate(
                    ref=entry.canonical_name,
                    entry=result,
                    score=score,
                    exact=is_exact,
                )
            )
        matches.sort(key=lambda item: (not item.exact, -item.score, item.ref))
        return matches


class SkillDiscoveryRuntime:
    def __init__(
        self,
        *,
        capability_catalog: RuntimeCatalog,
    ) -> None:
        self._catalog = capability_catalog

    def search(
        self,
        query: str,
        *,
        surface: SkillSurface,
        limit: int = 5,
    ) -> list[SkillDiscoveryEntry]:
        """首轮自动路由使用的单路检索；Agent 双查询走 ``search_bilingual``。"""
        candidates = self._candidates(surface)
        return [candidate.entry for candidate in self._rank(query, candidates)[:limit]]

    def search_bilingual(
        self,
        query_zh: str,
        query_en: str,
        *,
        surface: SkillSurface,
        limit: int = 5,
    ) -> list[SkillDiscoveryEntry]:
        candidates = self._candidates(surface)
        rankings = [
            self._rank(query, candidates)
            for query in _distinct_queries(query_zh, query_en)
        ]
        return _fuse_rankings(rankings, limit=limit)

    def _rank(
        self,
        query: str,
        candidates: list[SkillCatalogEntry],
    ) -> list[_RankedCandidate[SkillDiscoveryEntry]]:
        tokens = _tokenize_query(query)
        exact_ref = query.strip().lower()
        matches: list[_RankedCandidate[SkillDiscoveryEntry]] = []
        for skill in candidates:
            skill_ref = qualified_id(skill.expert_name, skill.name)
            score = _score_text(
                tokens,
                skill_ref,
                skill.name,
                getattr(skill.manifest, "name_zh", None) or "",
                skill.description,
                skill.expert_name or "",
                skill.expert_description or "",
            )
            if score <= 0:
                continue
            is_exact = exact_ref in {skill_ref.lower(), skill.name.lower()}
            entry = SkillDiscoveryEntry(
                name=skill.name,
                description=skill.description[:200],
                expert_name=skill.expert_name,
            )
            matches.append(
                _RankedCandidate(
                    ref=skill_ref,
                    entry=entry,
                    score=score,
                    exact=is_exact,
                )
            )
        matches.sort(key=lambda item: (not item.exact, -item.score, item.ref))
        return matches

    def list_all(self, *, surface: SkillSurface) -> list[SkillDiscoveryEntry]:
        """零结果兜底：返回当前作用域全部技能引用，不含描述、不做截断。"""
        entries = [
            SkillDiscoveryEntry(
                name=skill.name,
                expert_name=skill.expert_name,
            )
            for skill in self._candidates(surface)
        ]
        return sorted(entries, key=lambda entry: entry.skill_ref)

    def _candidates(self, surface: SkillSurface) -> list[SkillCatalogEntry]:
        return list(surface.entries_by_ref.values())
