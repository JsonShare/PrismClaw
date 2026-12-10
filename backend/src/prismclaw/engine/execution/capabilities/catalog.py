from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from prismclaw.engine.toolkit.registry.governance import resolve_registry_tool_governance
from prismclaw.engine.toolkit.registry.registry import ToolRegistry
from prismclaw.schema.services.skills import SkillInvocationState, resolve_skill_name

if TYPE_CHECKING:
    from prismclaw.engine.experts.scope import ToolSurface
    from prismclaw.engine.toolkit.registry.tool_runtime import Tool
    from prismclaw.schema.services.skills import SkillManifest


@dataclass(frozen=True, slots=True)
class SkillCatalogEntry:
    name: str
    description: str
    location: str
    instructions: str
    manifest: Any
    expert_name: str | None = None
    origin: str | None = None
    expert_description: str | None = None


@dataclass(frozen=True, slots=True)
class SkillResolution:
    """Result of the catalog's single exact-name resolution pass."""

    kind: Literal["resolved", "not_found"]
    entry: SkillCatalogEntry | None = None


@dataclass(frozen=True, slots=True)
class ToolCatalogEntry:
    canonical_name: str
    llm_name: str
    description: str
    tool_class: str
    effect_class: str
    deferred: bool = False
    parent_block_reason: str | None = None


@dataclass(frozen=True, slots=True)
class AgentCatalogEntry:
    name: str
    description: str
    manifest: Any
    expert_name: str | None = None
    origin: str | None = None
    expert_description: str | None = None
    expert_root: Path | None = None


@dataclass(slots=True)
class RuntimeCatalog:
    """Unified runtime catalog.

    This is the listing-grade, runner-scoped fact source for skills, tools, and
    agents. Skill/agent entries are assembled once from runtime registries and
    providers, then passed through the runner instead of re-querying discovery
    sources ad hoc.
    """

    tool_registry: ToolRegistry | None = None
    skill_entries: tuple[SkillCatalogEntry, ...] = field(default_factory=tuple)
    agent_entries: tuple[AgentCatalogEntry, ...] = field(default_factory=tuple)

    def list_skill_entries(self) -> list[SkillCatalogEntry]:
        entries = list(self.skill_entries)
        entries.sort(key=lambda item: (item.name, item.expert_name or ""))
        return entries

    def resolve_skill_reference(self, skill_name: str) -> SkillResolution:
        """Resolve only an exact skill name, with the existing case-folded fallback."""
        entries = self.list_skill_entries()
        resolved_name = resolve_skill_name(skill_name, entries)
        if resolved_name is None:
            return SkillResolution(kind="not_found")
        return SkillResolution(
            kind="resolved",
            entry=self._pick_entry(entries, resolved_name),
        )

    @staticmethod
    def _pick_entry(
        entries: list[SkillCatalogEntry],
        name: str,
    ) -> SkillCatalogEntry:
        """Pick one entry without using catalog order to break name conflicts."""
        candidates = [entry for entry in entries if entry.name == name]
        if not candidates:
            raise LookupError(f"Skill {name!r} not found.")
        if len(candidates) == 1:
            return candidates[0]
        owners = sorted(entry.expert_name or "<project>" for entry in candidates)
        raise LookupError(
            f"Skill {name!r} is ambiguous across experts: {', '.join(owners)}; "
            "resolve it through the current SkillView."
        )

    def get_skill_entry(self, skill_name: str) -> SkillCatalogEntry | None:
        """Return the uniquely named catalog entry, or None when the name is absent."""
        resolution = self.resolve_skill_reference(skill_name)
        return resolution.entry if resolution.kind == "resolved" else None

    def resolve_skill_manifest(self, skill_name: str) -> SkillManifest | None:
        entry = self.get_skill_entry(skill_name)
        return entry.manifest if entry is not None else None

    def list_tool_entries(
        self,
        *,
        subagent_depth: int = 0,
    ) -> list[ToolCatalogEntry]:
        if self.tool_registry is None:
            return []
        tools = self.tool_registry.list_tools(
            allowed_names=None,
            subagent_depth=subagent_depth,
        )
        return [self._tool_entry_from_tool(tool, subagent_depth=subagent_depth) for tool in tools]

    def list_visible_tool_entries(
        self,
        *,
        visible_names: set[str],
        subagent_depth: int = 0,
    ) -> list[ToolCatalogEntry]:
        """按本轮可见集列举工具条目。

        ``visible_names`` 来自 ``TurnPlan.toolset.visible_tools_for_llm``——
        唯一治理点算出的结果。此处不再重跑 governance：那会是一次重复计算，
        且历史实现漏传 ``allowed_tool_owners``，导致 ``<tools>`` 段列出模型实际
        调不到的工具（SDD D14）。
        """
        if self.tool_registry is None:
            return []
        tools = self.tool_registry.list_tools(
            allowed_names=set(visible_names),
            subagent_depth=subagent_depth,
        )
        return [self._tool_entry_from_tool(tool, subagent_depth=subagent_depth) for tool in tools]

    def list_searchable_tool_entries(
        self,
        *,
        skill_invocation: SkillInvocationState | None = None,
        discovered_tools: set[str] | None = None,
        subagent_depth: int = 0,
        headless: bool = False,
        tool_surface: ToolSurface | None = None,
    ) -> list[ToolCatalogEntry]:
        if self.tool_registry is None:
            return []
        resolved_toolset = resolve_registry_tool_governance(
            self.tool_registry,
            skill_invocation=skill_invocation,
            discovered_tools=discovered_tools,
            subagent_depth=subagent_depth,
            headless=headless,
            tool_surface=tool_surface,
        )
        searchable_names = set(resolved_toolset.searchable_tools)
        tools = self.tool_registry.list_tools(
            allowed_names=searchable_names,
            subagent_depth=subagent_depth,
        )
        return [self._tool_entry_from_tool(tool, subagent_depth=subagent_depth) for tool in tools]

    def list_agent_entries(self) -> list[AgentCatalogEntry]:
        entries = list(self.agent_entries)
        entries.sort(key=lambda item: item.name)
        return entries

    def get_agent_entry(
        self,
        agent_name: str,
        *,
        expert_name: str | None = None,
    ) -> AgentCatalogEntry | None:
        """Resolve canonical ``owner:agent`` or a unique bare agent ID.

        Expert descriptors use qualified canonical IDs, while team manifests
        and dispatch arguments use the local Agent ID.  ``expert_name`` scopes
        bare lookup to the active package so repeated role IDs across teams do
        not become ambiguous or cross package boundaries.
        """
        exact = [entry for entry in self.agent_entries if entry.name == agent_name]
        if expert_name is not None:
            own_exact = [entry for entry in exact if entry.expert_name == expert_name]
            if len(own_exact) == 1:
                return own_exact[0]
            if len(own_exact) > 1:
                return None
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1 or ":" in agent_name:
            return None
        candidates = [
            entry for entry in self.agent_entries
            if entry.name.rsplit(":", 1)[-1] == agent_name
        ]
        if expert_name is not None:
            own = [entry for entry in candidates if entry.expert_name == expert_name]
            if len(own) == 1:
                return own[0]
            if len(own) > 1:
                return None
        if len(candidates) != 1:
            return None
        # 唯一的外团条目也返回，让团队守卫产生明确的 ownership 拒绝；
        # 不代表该条目可用于当前团队执行。
        return candidates[0]

    def count_agent_entries(self) -> int:
        return len(self.agent_entries)

    def _tool_entry_from_tool(
        self,
        tool: Tool,
        *,
        subagent_depth: int,
    ) -> ToolCatalogEntry:
        parent_block_reason = None
        raw_scope = getattr(tool, "visibility_scope", "all")
        parent_only = bool(getattr(tool, "parent_only", False))
        if subagent_depth <= 0 and raw_scope == "subagent_only":
            parent_block_reason = "tool_hidden_for_main_agent"
        elif subagent_depth > 0 and (raw_scope == "main_only" or parent_only):
            parent_block_reason = "tool_hidden_for_subagent"
        return ToolCatalogEntry(
            canonical_name=tool.name,
            llm_name=ToolRegistry.to_llm_name(tool.name),
            description=getattr(tool, "description", "") or "",
            tool_class=getattr(tool, "tool_class", "write"),
            effect_class=str(getattr(tool, "effect_class", "unknown_effect")),
            deferred=bool(getattr(tool, "deferred", False)),
            parent_block_reason=parent_block_reason,
        )
