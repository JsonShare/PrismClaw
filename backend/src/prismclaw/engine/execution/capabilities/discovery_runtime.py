from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
    SkillCatalogEntry,
    ToolCatalogEntry,
)
from prismclaw.schema.services.skills import SkillInvocationState

if TYPE_CHECKING:
    from prismclaw.engine.execution.capabilities.view import SkillSurface
    from prismclaw.engine.experts.scope import ToolSurface

_QUERY_TOKEN_RE = re.compile(r"[a-z0-9_:+.-]+|[\u4e00-\u9fff]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_EXCLUDED_TOOL_NAMES = frozenset(
    {
        "tool_search",
        "skill_search",
        "search_plugins",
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
    score: int


@dataclass(frozen=True)
class SkillDiscoveryEntry:
    name: str
    description: str
    location: str
    score: int
    expert_name: str | None = None
    expert_description: str | None = None


class ToolDiscoveryRuntime:
    def __init__(self, *, capability_catalog: RuntimeCatalog) -> None:
        self._catalog = capability_catalog

    def visible_surface(
        self,
        *,
        skill_invocation: SkillInvocationState | None = None,
        discovered_tools: set[str] | None = None,
        subagent_depth: int = 0,
        headless: bool = False,
        tool_surface: ToolSurface | None = None,
    ) -> list[ToolCatalogEntry]:
        return self._catalog.list_searchable_tool_entries(
            skill_invocation=skill_invocation,
            discovered_tools=discovered_tools,
            subagent_depth=subagent_depth,
            headless=headless,
            tool_surface=tool_surface,
        )

    def search_visible_surface(
        self,
        query: str,
        visible_surface: list[ToolCatalogEntry],
        *,
        limit: int = 5,
    ) -> list[ToolDiscoveryEntry]:
        tokens = _tokenize_query(query)
        matches: list[ToolDiscoveryEntry] = []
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
            matches.append(
                ToolDiscoveryEntry(
                    name=entry.llm_name,
                    canonical_name=entry.canonical_name,
                    description=entry.description,
                    tool_class=entry.tool_class,
                    effect_class=entry.effect_class,
                    score=score,
                )
            )
        matches.sort(key=lambda item: (-item.score, item.name))
        return matches[:limit]

    def search(
        self,
        query: str,
        *,
        skill_invocation: SkillInvocationState | None = None,
        discovered_tools: set[str] | None = None,
        subagent_depth: int = 0,
        limit: int = 5,
        tool_surface: ToolSurface | None = None,
    ) -> list[ToolDiscoveryEntry]:
        return self.search_visible_surface(
            query,
            self.visible_surface(
                skill_invocation=skill_invocation,
                discovered_tools=discovered_tools,
                subagent_depth=subagent_depth,
                tool_surface=tool_surface,
            ),
            limit=limit,
        )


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
        workspace_path: Path,
        limit: int = 5,
    ) -> list[SkillDiscoveryEntry]:
        """搜索技能。全量匹配，返回 name + description（200 字截断），不返回 instructions。

        包名与包描述参与评分；instructions 仅在技能激活时按需加载。
        """
        _ = workspace_path
        tokens = _tokenize_query(query)
        matches: list[SkillDiscoveryEntry] = []
        for skill in self._candidates(surface):
            score = _score_text(
                tokens,
                skill.name,
                getattr(skill.manifest, "name_zh", None) or "",
                skill.description,
                skill.expert_name or "",
                skill.expert_description or "",
            )
            if score <= 0:
                continue
            matches.append(
                SkillDiscoveryEntry(
                    name=skill.name,
                    description=skill.description[:200],
                    location=skill.location,
                    score=score,
                    expert_name=skill.expert_name,
                    expert_description=skill.expert_description,
                )
            )
        matches.sort(key=lambda item: (-item.score, item.name))
        return matches[:limit]

    def list_all(
        self,
        *,
        surface: SkillSurface,
        workspace_path: Path,
        limit: int = 40,
    ) -> list[SkillDiscoveryEntry]:
        """无关键词兜底：返回全部技能（0 结果时由 SkillSearchTool 调用，避免模型盲目重试）。"""
        _ = workspace_path
        entries: list[SkillDiscoveryEntry] = []
        for skill in self._candidates(surface):
            entries.append(
                SkillDiscoveryEntry(
                    name=skill.name,
                    description=skill.description[:200],
                    location=skill.location,
                    score=0,
                    expert_name=skill.expert_name,
                    expert_description=skill.expert_description,
                )
            )
        entries.sort(key=lambda item: item.name)
        return entries[:limit]

    def _candidates(self, surface: SkillSurface) -> list[SkillCatalogEntry]:
        metadata = {
            id(entry.manifest): entry for entry in self._catalog.list_skill_entries()
        }
        return [metadata[id(manifest)] for manifest in surface.by_name.values()]
