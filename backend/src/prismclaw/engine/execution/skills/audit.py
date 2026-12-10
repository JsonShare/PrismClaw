from __future__ import annotations

import hashlib
import logging
import time
from typing import Any

from prismclaw.engine.execution.capabilities.catalog import SkillCatalogEntry
from prismclaw.engine.execution.checkpoint import InvokedSkillRecord, RunSnapshot
from prismclaw.schema.services.skills import SkillIdentity

logger = logging.getLogger(__name__)


def render_activation_messages(messages: object) -> str:
    if not isinstance(messages, list):
        return ""
    fragments: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            fragments.append(content.strip())
    return "\n\n".join(fragments)


def record_skill_activation(
    *,
    snapshot: RunSnapshot,
    identity: SkillIdentity,
    entry: SkillCatalogEntry | None,
    append_messages: list[dict[str, Any]] | None = None,
    agent_id: str | None = None,
    execution_mode: str = "inline",
    allowed_tools: list[str] | None = None,
    clear_after_terminal_result: bool = True,
    session_id: str = "",
) -> None:
    """按完整技能身份 upsert 本轮激活审计，不区分启动与工具激活入口。"""
    rendered_prompt = render_activation_messages(append_messages)
    record = InvokedSkillRecord(
        identity=identity,
        skill_path=entry.location if entry is not None else "",
        content_digest=(
            hashlib.sha1(rendered_prompt.encode("utf-8")).hexdigest()[:16]
            if rendered_prompt
            else ""
        ),
        rendered_prompt_fragment=rendered_prompt,
        agent_id=agent_id,
        invoked_at_epoch_ms=int(time.time() * 1000),
        execution_mode=execution_mode,
        allowed_tools=allowed_tools,
        clear_after_terminal_result=clear_after_terminal_result,
    )
    records = snapshot.invoked_skill_state.records
    for index, existing in enumerate(records):
        if existing.identity == identity:
            records[index] = record
            break
    else:
        records.append(record)
    logger.info(
        "skill_invoked identity=%s origin=%s session=%s",
        identity.qualified_name,
        identity.origin or "",
        session_id,
    )
