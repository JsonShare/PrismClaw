from __future__ import annotations

from collections.abc import Iterable

from prismclaw.engine.experts.registry.expert_registry import ExpertRegistry
from prismclaw.schema.agent.session import SessionHeader
from prismclaw.schema.services.experts import ExpertError, ExpertErrorCode
from prismclaw.schema.session.event_logger import SessionEventLogger
from prismclaw.schema.storage.storage_types import SessionStore

_event_logger = SessionEventLogger()
MAX_SELECTED_SKILLS = 20


async def replace_session_skill_selection(
    session_id: str,
    skill_ids: Iterable[str],
    *,
    session_store: SessionStore,
    expert_registry: ExpertRegistry,
) -> SessionHeader:
    selected = list(dict.fromkeys(skill_ids))
    tree = await session_store.load(session_id)
    if tree is None:
        raise LookupError(f"Session {session_id!r} not found.")

    # 资产裁剪后，持久化列表里可能已有失效或超限的历史 ID。允许保留或删除
    # 这些历史值，否则 DELETE 会被其他坏 ID / 旧数量阻塞；新增选择仍受限。
    previous_ids = set(tree.header.selected_skill_ids)
    has_new_ids = any(skill_id not in previous_ids for skill_id in selected)
    if has_new_ids and len(selected) > MAX_SELECTED_SKILLS:
        raise ExpertError(
            ExpertErrorCode.SKILL_SELECTION_LIMIT,
            f"At most {MAX_SELECTED_SKILLS} skills can be selected.",
            {"limit": MAX_SELECTED_SKILLS, "count": len(selected)},
        )
    known_skill_ids = set(expert_registry.known_skill_ids())
    for skill_id in selected:
        if skill_id not in previous_ids and skill_id not in known_skill_ids:
            raise ExpertError(
                ExpertErrorCode.EXPERT_NOT_FOUND,
                f"Skill {skill_id!r} is not deployed.",
                {"skill_id": skill_id},
            )
    header_update = {"selected_skill_ids": selected}
    await session_store.commit_events(
        [
            _event_logger.request_header(
                session_id,
                header_update,
                reason="skill_selection",
            )
        ]
    )
    return tree.header.model_copy(update=header_update)


__all__ = ["replace_session_skill_selection"]
