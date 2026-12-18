"""会话级能力装配：由 ``header.expert_id`` + 部署状态推导出的唯一运行期作用域。

设计约束（expert-refactor-3.0 §4.3）：

- 意图事实源是 ``SessionHeader.expert_id``；环境事实源是 ``EnvironmentCatalogSnapshot``。
  本模块只做纯函数派生，不写状态、不落库。
- 纯函数构建，每个 run 一次；同一份对象同时供人格、工具面、技能、MCP 消费。
- 只携带路径与集合，不携带人格正文（避免 200KB 文本随对象复制）。
- ``none`` / ``expert`` / ``rejected`` 三态共用同一份字段契约，消费点只按
  ``kind`` 分派，不再依赖具体 Scope 子类或条件属性。

与方案文本的有意偏差（减法）：方案列出的 ``skill_ids`` / ``agent_ids`` / ``allows_skill``
在本期没有真实消费点——技能与子代理的授权口径都是「包级」的（``allowed_tool_owners``
按 ``expert_name`` 判定），逐技能/逐代理集合只会成为第二个事实源。因此本对象先只保留
``tool_owners``，待出现逐项消费点再引入，避免新增无用属性。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Literal

from prismclaw.engine.execution.tools.expert_mode import (
    DEFERRED_TEAM_TOOLS,
    EXPERT_MODE_TOOLS,
    TEAM_LEAD_TOOLS,
)
from prismclaw.engine.experts.codes import ExpertError, ExpertErrorCode
from prismclaw.engine.experts.loading.load_result import ExpertPackage
from prismclaw.engine.experts.manifest.manifest import expert_kind
from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
from prismclaw.infra.environment_catalog import EnvironmentCatalogSnapshot
from prismclaw.schema.agent.session import SessionHeader
from prismclaw.schema.services.skills import qualified_id

# 专家只能由用户显式选择；模型/场景/模板等隐式激活通道已删除。
# 旧会话里若残留 model/scene 等 source，不得被当成用户选择而生效。
_ACTIVATION_SOURCES = frozenset({"user"})


@dataclass(frozen=True, slots=True)
class ToolSurface:
    """专家模式的工具面；MCP 工具不参与，按专家包作用域单独治理。"""

    active: frozenset[str]
    deferred: frozenset[str]
    member: frozenset[str]
    restricted: bool

    def allows(
        self,
        tool_name: str,
        *,
        member: bool = False,
        include_deferred: bool = False,
    ) -> bool:
        if ":" in tool_name or not self.restricted:
            return True
        allowed = self.member if member else self.deferred if include_deferred else self.active
        return tool_name in allowed


# 用户未选专家：全量工具面。``restricted=False`` 让 governance 直接放行，
# 集合内容只用于诊断输出，不参与判定。
UNRESTRICTED_SURFACE = ToolSurface(
    active=EXPERT_MODE_TOOLS,
    deferred=EXPERT_MODE_TOOLS,
    member=EXPERT_MODE_TOOLS,
    restricted=False,
)

# 默认全拒工具面；无专家与已激活专家的构建路径会显式提供各自工具面。
EMPTY_SURFACE = ToolSurface(
    active=frozenset(),
    deferred=frozenset(),
    member=frozenset(),
    restricted=True,
)


@dataclass(frozen=True, slots=True)
class RejectInfo:
    code: ExpertErrorCode
    expert_id: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Scope:
    kind: Literal["none", "expert", "rejected"]
    owner: str | None = None
    expert_type: Literal["agent", "team"] | None = None
    lead_agent: str | None = None
    allowlist: frozenset[str] = frozenset()
    tool_surface: ToolSurface = EMPTY_SURFACE
    tool_owners: frozenset[str] = frozenset()
    member: bool = False
    reject: RejectInfo | None = None
    expert: ExpertPackage | None = None
    persona_source: Path | None = None


class PromptMode(StrEnum):
    """提示词段集合的唯一真源（PR-3）。

    四态由 ``Scope``/会话派生（``resolve_prompt_mode``），段函数按 mode 判定，
    不再按工具名做字符串探测：

    - ``NONE``：未选专家的主会话——`<experts>`（推荐/委派）+ `<expert_discovery>`
      （目录非空时）+ `<skills>` + `<delegation>`/`<subagents>`。
    - ``EXPERT_MEMBER``：专家人格为主体的执行位（单专家会话、团队成员）——省略
      `<experts>`/`<expert_discovery>`/`<skills>` 与委派段；Q1 单专家彻底禁委派。
    - ``EXPERT_LEAD``：团队 lead（会话级或派发级）——`<experts>` 仅列表（供
      `sub_agent` 委派）+ `<delegation>`/`<subagents>`；不带推荐规则。
    - ``SUBAGENT``：无专家身份的普通子代理——省略 `<experts>`/`<expert_discovery>`
      与委派段（delegation 仅 NONE / EXPERT_LEAD）。
    """

    NONE = "none"
    EXPERT_MEMBER = "expert-member"
    EXPERT_LEAD = "expert-lead"
    SUBAGENT = "subagent"


def resolve_prompt_mode(scope: Scope | None, *, subagent_depth: int = 0) -> PromptMode:
    """PromptMode 唯一真源：由 Scope（会话作用域）+ 子代理深度派生。

    派生规则（段集合矩阵见 ``test_prompt_mode_routing``）：

    - ``kind == "expert"`` 且 ``expert_type == "team"`` 且非 ``member`` →
      ``EXPERT_LEAD``（仅团队 lead 持 ``sub_agent`` 委派面）；
    - ``kind == "expert"``（单专家会话 / 团队成员）→ ``EXPERT_MEMBER``；
    - 其余（未选专家、作用域不可用）：``subagent_depth > 0`` → ``SUBAGENT``，
      否则 ``NONE``。

    rejected 作用域按「未选专家」落点：run 入口早退，提示词不会渲染。
    """
    if scope is not None and scope.kind == "expert":
        if scope.expert_type == "team" and not scope.member:
            return PromptMode.EXPERT_LEAD
        return PromptMode.EXPERT_MEMBER
    return PromptMode.SUBAGENT if subagent_depth > 0 else PromptMode.NONE


def prompt_mode_from_session(
    expert_id: str | None,
    *,
    subagent_depth: int = 0,
) -> PromptMode:
    """``resolve_prompt_mode`` 的会话级降级入口（Scope 对象不可用时使用）。

    事实粒度只到「是否已选专家」：expert-lead / expert-member 的区分需要
    ``Scope.expert_type``，SessionHeader 携带不了，故统一按 ``EXPERT_MEMBER``
    收敛。对唯一现消费点 ``_build_expert_discovery``（只判 mode == NONE）逐例
    等价：NONE ⟺ 未选专家 且 非子代理。完整四态请用 ``resolve_prompt_mode``。
    """
    return resolve_prompt_mode(
        Scope(kind="expert") if expert_id else None,
        subagent_depth=subagent_depth,
    )


def build_session_scope(
    header: SessionHeader,
    catalog: EnvironmentCatalogSnapshot,
    *,
    selected_skill_ids: Iterable[str] | None = None,
) -> Scope:
    """唯一权威判定：三态之一，且每态字段自洽。"""
    expert_registry = catalog.expert_registry

    rejection = _activation_rejection(header)
    expert_package: ExpertPackage | None = None
    if rejection is None:
        try:
            expert_package = _find_expert(header, expert_registry)
        except ExpertError as exc:
            rejection = Scope(
                kind="rejected",
                reject=RejectInfo(
                    code=exc.code,
                    expert_id=header.expert_id or "",
                    reason=exc.message,
                ),
            )
    if expert_package is None and header.expert_id and rejection is None:
        rejection = Scope(
            kind="rejected",
            reject=RejectInfo(
                code=ExpertErrorCode.EXPERT_UNAVAILABLE,
                expert_id=header.expert_id,
                reason="expert is not deployed or loaded",
            ),
        )

    if rejection is not None:
        return rejection

    if expert_package is not None:
        # 单独命名：rejection 到这一行必然是 None（非 None 已在上方 return），
        # 复用同一个变量名会把 Scope 与 RejectInfo 两种类型混在一起。
        skill_rejection = _expert_skill_selection_rejection(
            expert_package,
            expert_registry,
            selected_skill_ids=_selected_skill_ids(header, selected_skill_ids),
        )
        if skill_rejection is not None:
            return Scope(kind="rejected", reject=skill_rejection)
        tool_owners = {expert_package.name}
    else:
        tool_owners = _selected_skill_owners(
            header,
            expert_registry,
            selected_skill_ids=selected_skill_ids,
        )

    if expert_package is None:
        # 用户未选专家才是全量，这不是降级路径。
        return Scope(
            kind="none",
            tool_surface=UNRESTRICTED_SURFACE,
            tool_owners=frozenset(tool_owners),
        )
    expert_type = _expert_type(expert_package)
    manifest = expert_package.manifest
    return Scope(
        kind="expert",
        owner=expert_package.name,
        expert_type=expert_type,
        lead_agent=(
            manifest.agent_name if expert_type == "team" and manifest is not None else None
        ),
        allowlist=_lead_allowlist(expert_package),
        tool_surface=tool_surface_for_expert(expert_package),
        tool_owners=frozenset(tool_owners),
        expert=expert_package,
        persona_source=_persona_source(expert_package),
    )


def _activation_rejection(header: SessionHeader) -> Scope | None:
    if not header.expert_id:
        return None
    source = header.expert_activation_source
    if source is not None and source not in _ACTIVATION_SOURCES:
        return Scope(
            kind="rejected",
            reject=RejectInfo(
                code=ExpertErrorCode.EXPERT_UNAVAILABLE,
                expert_id=header.expert_id,
                reason=f"unsupported expert activation source: {source}",
            ),
        )
    return None


def _find_expert(header: SessionHeader, registry: ExpertRegistry) -> ExpertPackage | None:
    if not header.expert_id:
        return None
    return registry.get(header.expert_id)


def _expert_type(expert: ExpertPackage) -> Literal["agent", "team"]:
    """Scope 用 ``agent``/``team`` 两值；包清单用 ``expert``/``team``，此处只做词形转换。"""
    return "team" if expert_kind(expert.manifest) == "team" else "agent"


def _lead_allowlist(expert: ExpertPackage) -> frozenset[str]:
    manifest = expert.manifest
    if manifest is None:
        return frozenset()
    lead = next((agent for agent in expert.agents if agent.name == manifest.agent_name), None)
    return frozenset(lead.preload_skills) if lead is not None else frozenset()


def _selected_skill_ids(
    header: SessionHeader, selected_skill_ids: Iterable[str] | None
) -> set[str]:
    """本轮显式技能快照；None 仅表示沿用会话持久化投影。"""
    return set(header.selected_skill_ids if selected_skill_ids is None else selected_skill_ids)


def _expert_skill_selection_rejection(
    expert: ExpertPackage,
    registry: ExpertRegistry,
    *,
    selected_skill_ids: set[str],
) -> RejectInfo | None:
    """Validate persisted chips without conflating MCP namespaces with experts.

    Only skill IDs declared by a loaded expert package have a known expert
    owner. Unknown/MCP IDs are left to skill activation, which resolves their
    actual runtime source. A deleted skill is absent from the loaded package
    and is rejected by the existing missing-skill branch below.
    """
    declared_by_owner: dict[str, set[str]] = {}
    for package in registry.list_experts():
        declared_by_owner[package.name] = set(_qualified_skill_ids(package))

    external_owners = {
        owner
        for owner, declared in declared_by_owner.items()
        if owner != expert.name and selected_skill_ids & declared
    }
    if external_owners:
        return RejectInfo(
            code=ExpertErrorCode.EXTERNAL_SKILLS_CONFLICT,
            expert_id=expert.name,
            reason=(
                "当前专家会话只能使用本专家包技能，不能同时使用其他专家包技能："
                + "、".join(sorted(external_owners))
                + "。请取消这些技能选择后重新发起。"
            ),
        )

    own_declared = declared_by_owner.get(expert.name, set())
    for skill_id in sorted(selected_skill_ids):
        if ":" not in skill_id or skill_id.partition(":")[0] != expert.name:
            continue
        if skill_id not in own_declared:
            return RejectInfo(
                code=ExpertErrorCode.EXPERT_NOT_FOUND,
                expert_id=expert.name,
                reason=f"当前专家包已不包含所选技能：{skill_id}，请取消后重新发起。",
            )
    return None


def _selected_skill_owners(
    header: SessionHeader,
    registry: ExpertRegistry,
    *,
    selected_skill_ids: Iterable[str] | None,
) -> set[str]:
    """无专家会话中，本轮启用的专家技能快照所属包。"""
    selected = _selected_skill_ids(header, selected_skill_ids)
    if not selected:
        return set()
    owners: set[str] = set()
    for expert in registry.list_experts():
        declared = set(_qualified_skill_ids(expert))
        if selected & declared:
            owners.add(expert.name)
    return owners


def _qualified_skill_ids(expert: ExpertPackage) -> tuple[str, ...]:
    result: list[str] = []
    for skill in expert.skills:
        name = getattr(skill, "name", None)
        if not isinstance(name, str) or not name:
            continue
        result.append(qualified_id(expert.name, name))
    return tuple(result)


def _member_tools(disabled: Iterable[str] = ()) -> frozenset[str]:
    return EXPERT_MODE_TOOLS.difference(disabled)


def member_disabled_tools(scope: Scope | None) -> frozenset[str]:
    """当前团队作用域声明禁用的成员工具；非团队/无声明返回空集。"""
    if scope is None or scope.expert_type != "team":
        return frozenset()
    expert = scope.expert
    manifest = getattr(expert, "manifest", None) if expert is not None else None
    if manifest is None:
        return frozenset()
    return frozenset(getattr(manifest, "member_disabled_tools", ()) or ())


def apply_member_tool_policy(scope: Scope) -> Scope:
    """返回应用包级 memberDisabledTools 后的成员作用域。

    父团队派发会直接复用 parent Scope，因此不能只在构造函数里裁剪一次。
    """
    disabled = member_disabled_tools(scope)
    if not disabled:
        return scope
    surface = scope.tool_surface
    return replace(
        scope,
        tool_surface=ToolSurface(
            active=surface.active,
            deferred=surface.deferred,
            member=_member_tools(disabled),
            restricted=surface.restricted,
        ),
    )


def build_dispatch_scope(
    *,
    owner: str,
    expert_type: Literal["agent", "team"],
    lead_agent: str | None = None,
    allowlist: frozenset[str] = frozenset(),
    member: bool = False,
    disabled_member_tools: Iterable[str] = (),
) -> Scope:
    """流程 B 的派发级作用域：由被派专家包一次性构造，不读会话 header。

    与 ``build_session_scope`` 的区别：这里是调用级临时授权，不写持久化状态，
    人格仍走子代理自身 manifest.system_prompt，故 persona_source 恒为 None。
    """
    is_team = expert_type == "team"
    active = EXPERT_MODE_TOOLS | TEAM_LEAD_TOOLS if is_team else EXPERT_MODE_TOOLS
    deferred = active | DEFERRED_TEAM_TOOLS if is_team else active
    return Scope(
        kind="expert",
        owner=owner,
        expert_type="team" if is_team else "agent",
        lead_agent=lead_agent if is_team else None,
        allowlist=allowlist,
        tool_surface=ToolSurface(
            active=active,
            deferred=deferred,
            member=_member_tools(disabled_member_tools),
            restricted=True,
        ),
        tool_owners=frozenset({owner}),
        member=member,
        reject=None,
        expert=None,
        persona_source=None,
    )


def tool_surface_for_expert(expert: ExpertPackage) -> ToolSurface:
    """已激活专家的工具面。恒为受限面：入参不接受 None，避免「无专家」被写成受限面。"""
    is_team = _expert_type(expert) == "team"
    active = EXPERT_MODE_TOOLS | TEAM_LEAD_TOOLS if is_team else EXPERT_MODE_TOOLS
    deferred = active | DEFERRED_TEAM_TOOLS if is_team else active
    disabled = getattr(expert.manifest, "member_disabled_tools", ()) or ()
    return ToolSurface(
        active=active,
        deferred=deferred,
        member=_member_tools(disabled if is_team else ()),
        restricted=True,
    )


def _persona_source(expert: ExpertPackage) -> Path | None:
    if expert.manifest is None or expert.root_path is None:
        return None
    agent_name = expert.manifest.agent_name
    if not agent_name:
        return None
    path = expert.root_path / "agents" / f"{agent_name}.md"
    return path if path.is_file() else None


__all__ = [
    "EMPTY_SURFACE",
    "UNRESTRICTED_SURFACE",
    "PromptMode",
    "RejectInfo",
    "Scope",
    "ToolSurface",
    "build_dispatch_scope",
    "build_session_scope",
    "apply_member_tool_policy",
    "prompt_mode_from_session",
    "resolve_prompt_mode",
    "tool_surface_for_expert",
]
