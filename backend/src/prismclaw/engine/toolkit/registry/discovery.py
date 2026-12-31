from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
from prismclaw.engine.execution.capabilities.discovery_runtime import (
    SkillDiscoveryRuntime,
    ToolDiscoveryRuntime,
)
from prismclaw.engine.experts.manifest.manifest import expert_kind, parse_manifest
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext, error_result, text_result
from prismclaw.schema.content.content_types import StateDeltaArtifact, ToolResult

if TYPE_CHECKING:
    from prismclaw.engine.execution.capabilities.catalog import AgentCatalogEntry

_DISCOVERY_FIELDS = frozenset({"query_zh", "query_en", "_call_id"})
_QUERY_MAX_CHARS = 512
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_BILINGUAL_QUERY_GUIDE = (
    "一次调用同时填写 query_zh 和 query_en，表达同一任务的核心能力、领域、对象与交付物；"
    "不要把两种语言拼进同一字段，不要复制整段对话。精确名称、错误码和代码标识符原样保留，"
    "没有合适英文表达时允许两字段相同。同一意图成功检索一次即可；参数错误可修正一次，"
    "系统异常可重试，有效零结果先读完整索引，不得用近似查询反复重搜；"
    "从索引选定具体引用后查询其描述属于允许的精确再查。"
)


@dataclass(frozen=True, slots=True)
class DiscoveryQueries:
    zh: str
    en: str

    @property
    def audit_text(self) -> str:
        return f"zh: {self.zh} | en: {self.en}"


def _parse_discovery_queries(args: dict[str, Any]) -> DiscoveryQueries | str:
    unknown = set(args) - _DISCOVERY_FIELDS
    if unknown:
        return f"不支持的参数：{', '.join(sorted(unknown))}；只接受 query_zh 和 query_en。"
    values: dict[str, str] = {}
    for field in ("query_zh", "query_en"):
        raw = args.get(field)
        if not isinstance(raw, str) or not raw.strip():
            return f"缺少必填参数 {field}（非空字符串）。"
        value = _CONTROL_CHARS_RE.sub("", raw).strip()
        if not value:
            return f"缺少必填参数 {field}（非空字符串）。"
        if len(value) > _QUERY_MAX_CHARS:
            return f"{field} 超过 {_QUERY_MAX_CHARS} 字符上限。"
        values[field] = value
    return DiscoveryQueries(zh=values["query_zh"], en=values["query_en"])


def _query_text(queries: DiscoveryQueries) -> str:
    return f"中文检索式“{queries.zh}” / English query “{queries.en}”"


def _discovery_delta(
    matches: list[Any],
    visible_names: set[str],
    call_id: str,
    query: str,
) -> StateDeltaArtifact | None:
    discoveries = [
        {
            "canonical_name": match.canonical_name,
            "query": query,
            "discovered_via": "tool_search",
            "source_tool_name": "tool_search",
            "tool_call_id": call_id or None,
        }
        for match in matches
        if match.canonical_name not in visible_names
    ]
    return (
        StateDeltaArtifact(delta_type="tool_discoveries", tool_discoveries=discoveries)
        if discoveries
        else None
    )


def _tool_availability(canonical_name: str, visible_names: set[str]) -> str:
    return "当前可直接调用" if canonical_name in visible_names else "精确检索命中后下一轮解锁"


def _render_tool_fallback(
    queries: DiscoveryQueries,
    all_surface: list[Any],
    *,
    visible_names: set[str],
    skill_search_visible: bool,
) -> str:
    """0 结果兜底：只列索引，不借兜底批量发现/解锁工具。"""
    query = _query_text(queries)
    reroute = ""
    if skill_search_visible:
        reroute = (
            " 如果你要找的是可复用工作流或领域技能，而不是具体工具，请用 `skill_search` 检索。"
        )
    lines = [
        f"按关键词评分未匹配到工具“{query}”。",
        "",
        "### 当前作用域的完整工具索引（不是已解锁清单）：",
        "",
    ]
    for entry in all_surface:
        desc = (getattr(entry, "description", "") or "")[:120]
        availability = _tool_availability(entry.canonical_name, visible_names)
        lines.append(f"- `{entry.llm_name}`（{availability}）: {desc}")
        if entry.canonical_name != entry.llm_name:
            lines.append(f"  规范名称：`{entry.canonical_name}`")
    lines.append(
        "\n---\n"
        "标注“当前可直接调用”的工具按本轮 schema 调用；标注“精确检索命中后下一轮解锁”的工具"
        "本轮不能直接调用。从索引选定候选后，用其完整名称作为两路查询做一次精确检索；"
        "只有命中候选才会写入发现记录并在下一轮进入工具面。"
        f"若没有匹配项，改用通用工具。{reroute} 不要用相同或近似查询反复搜索。"
    )
    return "\n".join(lines)


def _render_tool_matches(
    queries: DiscoveryQueries,
    matches: list[Any],
    *,
    visible_names: set[str],
) -> str:
    query = _query_text(queries)
    lines = [
        f"基于“{query}”找到 {len(matches)} 个相关工具。",
        "",
        "### 检索结果：",
    ]
    for match in matches:
        availability = _tool_availability(match.canonical_name, visible_names)
        lines.append(f"#### 工具：`{match.name}`（{availability}）")
        if match.canonical_name != match.name:
            lines.append(f"**规范名称**：`{match.canonical_name}`")
        lines.append(f"**描述**：{match.description or '未提供描述。'}")
        lines.append(f"**类别**：`{match.tool_class}`")
        lines.append(f"**副作用**：`{match.effect_class}`")
        lines.append("")
    lines.append(
        "---\n“当前可直接调用”的工具可按本轮 schema 使用；"
        "“下一轮解锁”的工具在本次发现记录写入后的下一轮才进入可用工具面，"
        "不要在本轮伪造其工具调用。"
    )
    return "\n".join(lines)


def _render_skill_fallback(queries: DiscoveryQueries, all_skills: list[Any]) -> str:
    """0 结果兜底：列出当前作用域全部技能。"""
    query = _query_text(queries)
    lines = [
        f"按关键词评分未匹配到技能“{query}”。",
        "",
        "### 全部可用技能引用（完整清单，不含描述）：",
        "**关键：调用 `activate_skill` 工具时必须使用下方完全一致的名称字符串——"
        "不要重新输入、缩写或改变大小写。**",
        "",
    ]
    for match in all_skills:
        lines.append(f"- `{match.skill_ref}`")
    lines.append(
        "\n---\n"
        "若需要核对某项技能的描述，可用其完整引用作为两路查询检索一次；"
        "这是从索引选定具体候选后的精确查询，不属于近似重搜。"
        "选定后用完整引用调用 `activate_skill`；若都不符合，改用通用工具。"
    )
    return "\n".join(lines)


def _render_skill_matches(queries: DiscoveryQueries, matches: list[Any]) -> str:
    """渲染技能搜索结果：完整引用 + description（无 instructions）。"""
    query = _query_text(queries)
    lines = [
        f"根据“{query}”找到 {len(matches)} 个相关技能。",
        "",
        "### 可用技能：",
        "**下一步：用下方完全一致的技能引用调用 `activate_skill`"
        "（逐字符复制；不要缩写或改变大小写）。在你调用 `activate_skill` 之前，"
        "该技能尚未激活。**",
        "",
    ]
    for match in matches:
        lines.append(f"- `{match.skill_ref}`：{match.description or '未提供描述。'}")
    lines.append(
        "\n---\n"
        "请立即用最匹配技能的完整引用调用 `activate_skill`，然后遵循注入的指令。"
        "若这些技能都不匹配任务，请改用通用工具——不要猜测其他技能名。"
        "同样不要用近似查询重复运行 skill_search。"
    )
    return "\n".join(lines)


class ToolSearchTool:
    name = "tool_search"
    description = (
        "在当前可用工具中检索，找到适合某项能力或任务的工具。"
        "仅用于发现工具；如需发现技能，请使用 `skill_search`。" + _BILINGUAL_QUERY_GUIDE
    )
    tool_class = "read"
    parameters = {
        "type": "object",
        "properties": {
            "query_zh": {
                "type": "string",
                "description": "中文任务检索式；没有中文表达时填核心标识符。",
            },
            "query_en": {
                "type": "string",
                "description": "与 query_zh 同意图的英文检索式；保留精确工具名和代码标识符。",
            },
        },
        "required": ["query_zh", "query_en"],
        "additionalProperties": False,
    }
    side_effect = False
    effect_class = "pure_read"

    def __init__(self, *, capability_catalog: RuntimeCatalog) -> None:
        registry = capability_catalog.tool_registry
        if registry is None:
            raise RuntimeError("ToolSearchTool requires capability_catalog.tool_registry")
        self._registry = registry
        self._runtime = ToolDiscoveryRuntime(capability_catalog=capability_catalog)

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = args.get("_call_id", "")
        parsed = _parse_discovery_queries(args)
        if isinstance(parsed, str):
            return error_result(call_id, parsed)
        queries = parsed

        resolved_toolset = context.resolved_toolset
        if resolved_toolset is None:
            return error_result(call_id, "本轮工具治理快照缺失，暂时无法检索工具。")
        all_surface, visible_names = self._runtime.search_surface(
            resolved_toolset=resolved_toolset,
            subagent_depth=context.subagent_depth,
        )
        matches = self._runtime.search_bilingual(
            queries.zh,
            queries.en,
            all_surface,
            limit=5,
        )
        audit_query = queries.audit_text[:1024]
        skill_search_visible = any(entry.canonical_name == "skill_search" for entry in all_surface)
        if not matches:
            return text_result(
                call_id,
                _render_tool_fallback(
                    queries,
                    all_surface,
                    visible_names=visible_names,
                    skill_search_visible=skill_search_visible,
                ),
            )
        return text_result(
            call_id,
            _render_tool_matches(
                queries,
                matches,
                visible_names=visible_names,
            ),
            state_delta=_discovery_delta(matches, visible_names, call_id, audit_query),
        )


class SkillSearchTool:
    name = "skill_search"
    description = (
        "按主题、工作流或领域检索可用技能。仅用于发现技能；如需检索工具，请使用 `tool_search`。"
        + _BILINGUAL_QUERY_GUIDE
    )
    tool_class = "read"
    parameters = {
        "type": "object",
        "properties": {
            "query_zh": {
                "type": "string",
                "description": "中文任务检索式；没有中文表达时填核心标识符。",
            },
            "query_en": {
                "type": "string",
                "description": "与 query_zh 同意图的英文检索式；保留精确技能名和代码标识符。",
            },
        },
        "required": ["query_zh", "query_en"],
        "additionalProperties": False,
    }
    side_effect = False
    effect_class = "pure_read"

    def __init__(self, *, capability_catalog: RuntimeCatalog) -> None:
        self._runtime = SkillDiscoveryRuntime(
            capability_catalog=capability_catalog,
        )

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = args.get("_call_id", "")
        parsed = _parse_discovery_queries(args)
        if isinstance(parsed, str):
            return error_result(call_id, parsed)
        queries = parsed
        view = context.skill_view()
        matches = self._runtime.search_bilingual(
            queries.zh,
            queries.en,
            surface=view.surface,
            limit=5,
        )
        if not matches:
            all_skills = self._runtime.list_all(surface=view.surface)
            return text_result(call_id, _render_skill_fallback(queries, all_skills))
        return text_result(call_id, _render_skill_matches(queries, matches))


def _localized_text(value: object) -> str:
    """从 plugin.json 的中英双语字段取中文；纯字符串直返，缺 zh 时退 en。"""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("zh", "en"):
            text = value.get(key)
            if isinstance(text, str) and text:
                return text
    return ""


def _read_plugin_json(root: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads((root / ".plugin" / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _lead_entry_from_raw(
    entries: Sequence[AgentCatalogEntry],
    raw: dict[str, Any],
) -> AgentCatalogEntry | None:
    """lead 定位的唯一实现：plugin.json 的 agentName 与条目名后缀精确匹配。"""
    agent_name = raw.get("agentName")
    if not isinstance(agent_name, str) or not agent_name:
        return None
    return next((entry for entry in entries if entry.name.rsplit(":", 1)[-1] == agent_name), None)


def resolve_package_lead_entry(
    catalog: RuntimeCatalog,
    package_name: str,
) -> AgentCatalogEntry | None:
    """按专家包名定位该包的 lead 条目（`sub_agent` 委派用）。

    lead 定位与目录投影（`_expert_packages`）共用 `_lead_entry_from_raw` 这一份
    实现；本函数自己读一次 plugin.json（调用方只有包名，没有 raw）。解析口径：
    `expert_name == package_name` 且带 `expert_root` 的条目 → 读
    `<root>/.plugin/plugin.json` 的 `agentName` → 名字后缀精确匹配。不可解析
    （缺 plugin.json / 缺 agentName / 无匹配 lead）一律返回 None，不臆造、不降级。
    """
    entries = [
        entry
        for entry in catalog.list_agent_entries()
        if entry.expert_name == package_name and entry.expert_root is not None
    ]
    if not entries:
        return None
    # 上面过滤保证 expert_root 非 None；此处断言仅收窄静态类型，None 不可达
    lead_root = entries[0].expert_root
    assert lead_root is not None
    raw = _read_plugin_json(Path(lead_root))
    if raw is None:
        return None
    return _lead_entry_from_raw(entries, raw)


def _iter_package_plans(catalog: RuntimeCatalog) -> list[tuple[str, dict[str, Any], list[Any]]]:
    """包枚举的唯一实现：`(package, plugin.json raw, entries)`。

    专家包子代理按 ``expert_name`` 分组；每包只读一次 plugin.json（raw 同时供
    lead 定位、展示字段与 kind 判定）。无法读清单或无法定位 lead 的包跳过，
    不臆造条目——``recommend_experts`` 白名单（``_expert_packages``）与
    ``<experts>`` 目录行（``expert_package_positioning``）共用本枚举，
    两处名单不可能漂移。排序键 = package。
    """
    by_package: dict[str, list[Any]] = {}
    for entry in catalog.list_agent_entries() if catalog is not None else ():
        if entry.expert_name:
            by_package.setdefault(entry.expert_name, []).append(entry)

    plans: list[tuple[str, dict[str, Any], list[Any]]] = []
    for package, entries in by_package.items():
        roots = {entry.expert_root for entry in entries if entry.expert_root is not None}
        if not roots:
            continue
        root = Path(next(iter(roots)))
        raw = _read_plugin_json(root)
        if raw is None:
            continue
        if _lead_entry_from_raw(entries, raw) is None:
            continue
        plans.append((package, raw, entries))
    plans.sort(key=lambda plan: plan[0])
    return plans


def _expert_packages(catalog: RuntimeCatalog) -> list[dict[str, Any]]:
    """按专家包做确定性浅投影：唯一对外主键是 `package`，lead 名不外露。

    不打分、不重排，排序键 = package；无法定位 lead 的包跳过，不臆造条目。
    每包只读一次 plugin.json（raw 同时供 lead 定位、展示字段与 kind 判定）。
    """
    results: list[dict[str, Any]] = []
    for package, raw, entries in _iter_package_plans(catalog):
        lead = _lead_entry_from_raw(entries, raw)
        if lead is None:  # 枚举已保证；防御重算失败不臆造条目
            continue
        try:
            manifest = parse_manifest(raw)
        except ValueError:  # plugin.json 不合 schema：kind 按缺省「单体专家」
            manifest = None
        kind = expert_kind(manifest)
        results.append(
            {
                "package": package,
                "name": _localized_text(raw.get("displayName")) or package,
                "description": _localized_text(raw.get("displayDescription"))
                or lead.description
                or "",
                "scenarios": [
                    text for text in (_localized_text(tag) for tag in raw.get("tags") or []) if text
                ],
                "kind": "expert_team" if kind == "team" else "expert",
            }
        )
    return results


def expert_package_positioning(catalog: RuntimeCatalog) -> tuple[tuple[str, str, str], ...]:
    """``<experts>`` 目录行数据：`(package, displayName.zh, profession.zh)`。

    Q6 已决：定位 = `displayName.zh` + `profession.zh` 拼接，取自各包
    plugin.json，不新增 frontmatter 字段、不现场翻译（保 frozen 逐字节稳定）。
    枚举与 ``recommend_experts`` 白名单同源：目录行写什么包名，推荐工具就认
    什么包名。displayName 缺失退包名；profession 缺失留空串（渲染时省略该段），
    不臆造定位。
    """
    return tuple(
        (
            package,
            _localized_text(raw.get("displayName")) or package,
            _localized_text(raw.get("profession")),
        )
        for package, raw, _entries in _iter_package_plans(catalog)
    )


def matching_expert_package_candidates(
    raw_name: str,
    catalog: RuntimeCatalog,
) -> list[dict[str, Any]]:
    """把一个名字解析成专家包推荐候选；不是任何包的精确指称时返回空列表。

    供 ``activate_skill`` 兜底：模型拿专家包名（或其中文名）当技能名激活时，
    引擎把该包作为推荐候选交出去（卡片通道），而不是只回一句错误文本。
    匹配是精确指称判定（包名 / 展示名，大小写不敏感），不做模糊关键词——
    模糊匹配属于推荐判定，仍归模型或快判服务。
    """
    needle = raw_name.strip().lower()
    if not needle:
        return []
    for candidate in _expert_packages(catalog):
        if needle in {str(candidate["package"]).lower(), str(candidate["name"]).lower()}:
            return [candidate]
    return []


class RecommendExpertsTool:
    name = "recommend_experts"
    description = (
        "当任务需要专业判断、深入调研、特定专业角色或多角色协同，且当前会话未选定专家时，"
        "先从 `<experts>` 挑 1–3 个最匹配的专家包，用本工具提交为推荐卡片，再开始作答；"
        "查一两个事实、改格式、调代码等普通任务不要调用；本提示无 `<experts>` 目录时也不要调用。"
        "`package` 必须逐字取自 `<experts>`，不要编造；本工具不激活专家、不派发。"
    )
    tool_class = "read"
    side_effect = False
    effect_class = "pure_read"
    parameters = {
        "type": "object",
        "properties": {
            "candidates": {
                "type": "array",
                "minItems": 1,
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "properties": {
                        "package": {
                            "type": "string",
                            "description": "专家包名，逐字取自 `<experts>` 的 package",
                        },
                        "reason": {
                            "type": "string",
                            "description": "≤30 字推荐理由，展示在卡片上（可选）",
                        },
                    },
                    "required": ["package"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["candidates"],
        "additionalProperties": False,
    }

    def __init__(self, *, capability_catalog: RuntimeCatalog) -> None:
        self._catalog = capability_catalog

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = args.get("_call_id", "")
        if context.subagent_depth:
            # root-only（与 submit_* 同规）：推荐卡片是给用户点选的交互面，子代理
            # headless 调用不会出卡，静默成功会误导子代理把推荐写进文本交付。
            return error_result(
                call_id,
                "recommend_experts 仅主代理可用：子代理无法向用户呈现推荐卡片；"
                "请把候选结论交回主代理，由主代理调用 recommend_experts。",
                error_origin="policy",
            )
        catalog_by_package = {item["package"]: item for item in _expert_packages(self._catalog)}
        recommended: list[dict[str, Any]] = []
        candidates = args.get("candidates")
        if isinstance(candidates, list):
            seen: set[str] = set()
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    continue
                package = candidate.get("package")
                if not isinstance(package, str) or package not in catalog_by_package:
                    continue
                if package in seen:
                    continue
                seen.add(package)
                if len(recommended) >= 3:
                    break
                reason = candidate.get("reason")
                reason = reason.strip()[:30] if isinstance(reason, str) else ""
                item = {**catalog_by_package[package]}
                if reason:
                    item["reason"] = reason
                recommended.append(item)
        payload = {"recommended": recommended}
        return text_result(call_id, json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
