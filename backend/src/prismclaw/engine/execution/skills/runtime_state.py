from __future__ import annotations

from prismclaw.schema.services.skills import SkillInvocationState


def coerce_active_invocation(raw_state: object) -> SkillInvocationState | None:
    """读取运行时投影中的 active_invocation；无效状态直接视为未激活。"""
    if isinstance(raw_state, SkillInvocationState):
        return raw_state
    if not isinstance(raw_state, dict):
        return None
    raw = raw_state.get("active_invocation")
    if isinstance(raw, SkillInvocationState):
        return raw
    if not isinstance(raw, dict):
        return None
    try:
        return SkillInvocationState.model_validate(raw)
    except ValueError:
        return None
