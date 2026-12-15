"""交付物文件 ↔ 消息气泡绑定（主链路落库的单一真源）。

GET /api/sessions/{id}/messages 只从 OUTPUT_FILES CustomEntry 回填
output_files 元数据，前端据此渲染交付物文件卡片。定时任务已复用
chat_runner._run_chat 主链路，与普通 WebSocket 会话走同一段落库代码；
这里仍是唯一写入点——否则文件明明写在 outbox/，打开会话却看不到卡片。
"""

from __future__ import annotations

import logging

from prismclaw.schema.session.event_logger import SessionEventLogger
from prismclaw.schema.session.types import (
    OUTPUT_FILES_CUSTOM_TYPE,
    CustomEntry,
    generate_entry_id,
    now_iso,
)
from prismclaw.schema.storage.storage_types import SessionStore

logger = logging.getLogger(__name__)
_event_logger = SessionEventLogger()


def normalize_export_warnings(value: object) -> list[dict[str, str]]:
    """只接受固定的导出/排版失败结构，异常或未知字段一律丢弃。"""
    if not isinstance(value, list):
        return []
    normalized: list[dict[str, str]] = []
    for warning in value:
        if not isinstance(warning, dict):
            continue
        code = warning.get("code")
        fmt = warning.get("format")
        if code == "auto_export_failed" and isinstance(fmt, str) and fmt in {"docx", "pdf"}:
            normalized.append({"code": code, "format": fmt})
        elif code == "docx_style_failed" and fmt == "docx":
            normalized.append({"code": code, "format": "docx"})
    return normalized


async def persist_output_files_metadata(
    session_store: SessionStore | None,
    *,
    session_id: str,
    message_id: str,
    files: list[str],
    export_warnings: list[dict[str, str]] | None = None,
    force: bool = False,
) -> bool:
    """Bind outputs to an assistant message; return whether durable on success."""
    if session_store is None or not message_id:
        return False
    seen: set[str] = set()
    normalized: list[str] = []
    for f in files:
        if isinstance(f, str) and f.strip() and f.strip() not in seen:
            seen.add(f.strip())
            normalized.append(f.strip())
    warnings = normalize_export_warnings(export_warnings)
    if not normalized and not warnings and not force:
        return True
    try:
        tree = await session_store.load(session_id)
    except Exception:
        logger.warning("web.outbox.persist.load_failed", exc_info=True)
        return False
    if tree is None or message_id not in tree.entries:
        return False
    entry = CustomEntry(
        id=generate_entry_id(tree.all_entry_ids()),
        parent_id=tree.leaf_id,
        timestamp=now_iso(),
        custom_type=OUTPUT_FILES_CUSTOM_TYPE,
        data={
            "message_id": message_id,
            "files": normalized,
            "export_warnings": warnings,
            **({"clear": True} if force and not normalized and not warnings else {}),
        },
    )
    try:
        event = _event_logger.entry_updated(session_id, entry, leaf_id=entry.id)
        await session_store.commit_events([event])
    except Exception:
        logger.warning("web.outbox.persist.append_failed", exc_info=True)
        return False
    return True
