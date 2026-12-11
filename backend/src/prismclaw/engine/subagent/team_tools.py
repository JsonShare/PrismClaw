from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from prismclaw.engine.experts.codes import ExpertError, ExpertErrorCode
from prismclaw.engine.experts.manifest.manifest import expert_kind
from prismclaw.engine.subagent.team_registry import (
    TeamErrorCode,
    TeamRegistration,
    TeamRegistry,
    TeamRegistryUnavailableError,
    get_team_registry,
    load_team_manifest,
)
from prismclaw.engine.toolkit.registry.tool_runtime import (
    ToolContext,
    error_result,
    text_result,
)
from prismclaw.schema.content.content_types import ToolResult

if TYPE_CHECKING:
    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
    from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry


_PARAMETERS = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "description": "当前团队专家包的精确名称。",
        }
    },
    "required": ["name"],
    "additionalProperties": False,
}


def _identity(context: ToolContext) -> tuple[str, str, str]:
    scope = context.session_scope
    team_name = (
        scope.owner
        if scope is not None and scope.kind == "expert" and scope.expert_type == "team"
        else None
    ) or ""
    lead = (scope.lead_agent if scope is not None else None) or ""
    caller = context.subagent_name or lead or "unknown"
    return team_name, lead, caller


def _error(
    call_id: str,
    code: ExpertErrorCode | TeamErrorCode,
    *,
    team_name: str,
    agent_name: str,
    caller: str,
    reason: str,
) -> ToolResult:
    metadata = {
        "code": code.value,
        "team_name": team_name,
        "agent_name": agent_name,
        "caller": caller,
        "reason": reason,
    }
    return error_result(call_id, f"{code.value}: {reason}", metadata=metadata)


def _check_context(
    call_id: str,
    context: ToolContext,
    name: str,
) -> ToolResult | None:
    team_name, lead, caller = _identity(context)
    if not team_name or not lead:
        return _error(
            call_id,
            TeamErrorCode.TEAM_NOT_ACTIVE,
            team_name=name,
            agent_name="",
            caller=caller,
            reason="no team expert is active in the current run",
        )
    if (context.session_scope is not None and context.session_scope.member) or caller != lead:
        return _error(
            call_id,
            TeamErrorCode.TEAM_SPAWN_BY_MEMBER,
            team_name=team_name,
            agent_name="",
            caller=caller,
            reason="only the current team lead may manage the team registry",
        )
    if name != team_name:
        return _error(
            call_id,
            TeamErrorCode.TEAM_NAME_MISMATCH,
            team_name=team_name,
            agent_name="",
            caller=caller,
            reason="team name must exactly match the active expert package",
        )
    return None


class TeamRegistrationError(Exception):
    """团队注册不符合包契约；``code`` 与 ``metadata`` 直接对外暴露。"""

    def __init__(
        self,
        code: TeamErrorCode | ExpertErrorCode,
        reason: str,
        *,
        agent_name: str = "",
    ) -> None:
        self.code = code
        self.reason = reason
        self.agent_name = agent_name
        super().__init__(f"{code.value}: {reason}")


async def ensure_team_registered(
    registry: TeamRegistry,
    *,
    root: Path,
    team_name: str,
    lead: str,
    catalog: RuntimeCatalog,
) -> tuple[TeamRegistration, bool]:
    """幂等地把团队写进本次 run 的注册表。

    流程 A 由 ``team_create`` 触发，流程 B 由 ``sub_agent`` 派发前置触发；两处共用
    本函数，避免「谁能派成员」出现第二套校验口径。
    """
    try:
        existing = await registry.get(team_name)
    except TeamRegistryUnavailableError as exc:
        raise TeamRegistrationError(
            ExpertErrorCode.TEAM_REGISTRY_UNAVAILABLE, "team registry is unavailable"
        ) from exc
    if existing is not None:
        return existing, False

    try:
        manifest = load_team_manifest(root)
    except (ExpertError, OSError, ValueError) as exc:
        raise TeamRegistrationError(TeamErrorCode.TEAM_PACKAGE_INVALID, str(exc)) from exc

    team_info = manifest.team_info
    assert team_info is not None
    if manifest.name != team_name or team_info.lead_agent != lead:
        raise TeamRegistrationError(
            TeamErrorCode.TEAM_PACKAGE_INVALID,
            f"派发的 agent 不是该团队 lead（teamInfo.leadAgent = {team_info.lead_agent!r}）",
            agent_name=lead,
        )

    for member in team_info.member_agents:
        if not (Path(root) / "agents" / f"{member}.md").is_file():
            raise TeamRegistrationError(
                TeamErrorCode.TEAM_MEMBER_NOT_IN_PACKAGE,
                "declared team member has no Agent MD in the current package",
                agent_name=member,
            )

    for agent_name in (lead, *team_info.member_agents):
        entry = catalog.get_agent_entry(agent_name, expert_name=team_name)
        if entry is None or entry.expert_name != team_name:
            raise TeamRegistrationError(
                TeamErrorCode.TEAM_MEMBER_NOT_IN_PACKAGE,
                "agent catalog entry does not belong to the current team package",
                agent_name=agent_name,
            )

    try:
        registration, created = await registry.register(
            TeamRegistration(
                team_name=team_name,
                lead=lead,
                members=tuple(team_info.member_agents),
                expert_package=team_name,
            )
        )
    except TeamRegistryUnavailableError as exc:
        raise TeamRegistrationError(
            ExpertErrorCode.TEAM_REGISTRY_UNAVAILABLE, "team registry is unavailable"
        ) from exc
    return registration, created


class TeamCreateTool:
    name = "team_create"
    description = "在单次运行中注册当前团队及其清单成员；必须先注册，再通过 sub_agent 派发。"
    parameters = _PARAMETERS
    side_effect = True
    tool_class = "write"
    effect_class = "local_mutation"
    visibility_scope = "main_only"
    deferred = True

    def __init__(
        self,
        *,
        expert_registry: ExpertRegistry,
        capability_catalog: RuntimeCatalog,
    ) -> None:
        self._expert_registry = expert_registry
        self._capability_catalog = capability_catalog

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = str(args.get("_call_id") or "")
        raw_name = args.get("name")
        name = raw_name if isinstance(raw_name, str) else ""
        context_error = _check_context(call_id, context, name)
        if context_error is not None:
            return context_error
        team_name, lead, caller = _identity(context)
        return await self.register(
            call_id,
            context,
            team_name=team_name,
            lead=lead,
            caller=caller,
        )

    async def register(
        self,
        call_id: str,
        context: ToolContext,
        *,
        team_name: str,
        lead: str,
        caller: str,
    ) -> ToolResult:
        registry = get_team_registry(context, create=True)
        if registry is None:
            return _error(
                call_id,
                ExpertErrorCode.TEAM_REGISTRY_UNAVAILABLE,
                team_name=team_name,
                agent_name="",
                caller=caller,
                reason="team registry is unavailable",
            )
        expert = next(
            (
                candidate
                for candidate in self._expert_registry.list_experts()
                if candidate.name == team_name
                and expert_kind(candidate.manifest) == "team"
            ),
            None,
        )
        if expert is None:
            return _error(
                call_id,
                TeamErrorCode.TEAM_PACKAGE_INVALID,
                team_name=team_name,
                agent_name="",
                caller=caller,
                reason="active team package is not deployed",
            )
        try:
            registration, created = await ensure_team_registered(
                registry,
                root=Path(expert.root_path or expert.path),
                team_name=team_name,
                lead=lead,
                catalog=self._capability_catalog,
            )
        except TeamRegistrationError as exc:
            return _error(
                call_id,
                exc.code,
                team_name=team_name,
                agent_name=exc.agent_name,
                caller=caller,
                reason=exc.reason,
            )
        return self._success(call_id, registration, created=created)

    @staticmethod
    def _success(
        call_id: str,
        registration: TeamRegistration,
        *,
        created: bool,
    ) -> ToolResult:
        payload = {
            "status": "created" if created else "existing",
            "created": created,
            **registration.payload(),
        }
        return text_result(
            call_id,
            json.dumps(payload, ensure_ascii=False),
            metadata=payload,
        )


class TeamDeleteTool:
    name = "team_delete"
    description = "只注销当前运行中的团队注册；不会终止成员，成员清理由 subagent_control 负责。"
    parameters = _PARAMETERS
    side_effect = True
    tool_class = "write"
    effect_class = "local_mutation"
    visibility_scope = "main_only"
    deferred = True

    async def execute(self, args: dict[str, Any], context: ToolContext) -> ToolResult:
        call_id = str(args.get("_call_id") or "")
        raw_name = args.get("name")
        name = raw_name if isinstance(raw_name, str) else ""
        context_error = _check_context(call_id, context, name)
        if context_error is not None:
            return context_error
        team_name, _lead, caller = _identity(context)
        registry = get_team_registry(context)
        try:
            registration = await registry.delete(team_name) if registry is not None else None
        except TeamRegistryUnavailableError:
            return _error(
                call_id,
                ExpertErrorCode.TEAM_REGISTRY_UNAVAILABLE,
                team_name=team_name,
                agent_name="",
                caller=caller,
                reason="team registry is unavailable",
            )
        if registration is None:
            return _error(
                call_id,
                TeamErrorCode.TEAM_NOT_CREATED,
                team_name=team_name,
                agent_name="",
                caller=caller,
                reason="team is not registered in the current run",
            )
        payload = {"status": "deleted", **registration.payload()}
        return text_result(
            call_id,
            json.dumps(payload, ensure_ascii=False),
            metadata=payload,
        )


__all__ = [
    "TeamCreateTool",
    "TeamDeleteTool",
    "TeamRegistrationError",
    "ensure_team_registered",
]
