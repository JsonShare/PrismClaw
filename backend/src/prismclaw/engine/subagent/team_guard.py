from __future__ import annotations

from typing import Any, Protocol

from prismclaw.engine.experts.codes import ExpertErrorCode
from prismclaw.engine.subagent.team_registry import (
    TeamErrorCode,
    TeamRegistration,
    TeamRegistry,
    TeamRegistryUnavailableError,
)



class TeamGuardError(ValueError):
    def __init__(
        self,
        code: ExpertErrorCode | TeamErrorCode,
        *,
        team_name: str,
        agent_name: str,
        caller: str,
        reason: str,
    ) -> None:
        self.code = code
        self.team_name = team_name
        self.agent_name = agent_name
        self.caller = caller or "unknown"
        self.reason = reason
        super().__init__(f"{code.value}: {reason}")

    @property
    def metadata(self) -> dict[str, str]:
        return {
            "code": self.code.value,
            "team_name": self.team_name,
            "agent_name": self.agent_name,
            "caller": self.caller,
            "reason": self.reason,
        }


class TeamDispatchEntry(Protocol):
    """``guard_dispatch`` 对成员条目的**最小**需求。

    条目有两种来源：catalog 里的 ``AgentCatalogEntry``，以及单 agent 直配时
    在 tool.py 里现搭的 ``SimpleNamespace``（带 ``trusted_internal=True``，
    跳过专家包成员校验）。按真正被读取的字段声明，调用方就不必为了类型
    去伪造一个具体类。
    """

    # 声明成只读属性：AgentCatalogEntry 是 frozen dataclass，它的字段是只读的，
    # 用可变属性声明会让它不满足这个 Protocol。
    @property
    def name(self) -> str: ...

    @property
    def expert_name(self) -> str | None: ...

    @property
    def manifest(self) -> Any: ...


async def guard_dispatch(
    caller_agent: str,
    agent_name: str,
    team_name: str,
    *,
    registry: TeamRegistry | None,
    lead_agent: str,
    entry: TeamDispatchEntry | None,
    is_member: bool = False,
) -> TeamRegistration:
    caller = caller_agent or "unknown"
    if is_member or caller != lead_agent:
        raise TeamGuardError(
            TeamErrorCode.TEAM_SPAWN_BY_MEMBER,
            team_name=team_name,
            agent_name=agent_name,
            caller=caller,
            reason="only the current team lead may dispatch members",
        )

    try:
        registration = await registry.get(team_name) if registry is not None else None
    except TeamRegistryUnavailableError as exc:
        raise TeamGuardError(
            ExpertErrorCode.TEAM_REGISTRY_UNAVAILABLE,
            team_name=team_name,
            agent_name=agent_name,
            caller=caller,
            reason="team registry is unavailable",
        ) from exc
    if registration is None or registration.lead != lead_agent:
        raise TeamGuardError(
            TeamErrorCode.TEAM_NOT_CREATED,
            team_name=team_name,
            agent_name=agent_name,
            caller=caller,
            reason="team is not registered in the current run",
        )
    if agent_name == lead_agent:
        raise TeamGuardError(
            TeamErrorCode.TEAM_LEAD_SELF_SPAWN,
            team_name=team_name,
            agent_name=agent_name,
            caller=caller,
            reason="the team lead cannot spawn itself",
        )
    if entry is None or entry.name.rsplit(":", 1)[-1] != agent_name:
        raise TeamGuardError(
            TeamErrorCode.TEAM_MEMBER_UNKNOWN,
            team_name=team_name,
            agent_name=agent_name,
            caller=caller,
            reason="agent_name must exactly match a team member ID",
        )
    if not getattr(entry, "trusted_internal", False) and (
        entry.expert_name != registration.expert_package
        or agent_name not in registration.members
    ):
        raise TeamGuardError(
            TeamErrorCode.TEAM_MEMBER_NOT_IN_PACKAGE,
            team_name=team_name,
            agent_name=agent_name,
            caller=caller,
            reason="agent is not a member of the current expert package",
        )
    return registration


__all__ = ["TeamDispatchEntry", "TeamGuardError", "guard_dispatch"]
