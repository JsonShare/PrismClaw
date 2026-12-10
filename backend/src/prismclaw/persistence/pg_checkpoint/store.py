from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prismclaw.persistence.sql_runner import apply_core_schema

if TYPE_CHECKING:
    from prismclaw.schema.storage.persistence_types import RunSnapshotLike

_UPSERT = """
INSERT INTO pc_run_snapshots (
    run_id, session_id, payload, created_at, updated_at
) VALUES (
    :run_id, :session_id, CAST(:payload AS jsonb), :created_at, :updated_at
)
ON CONFLICT (run_id) DO UPDATE SET
    session_id = EXCLUDED.session_id,
    payload = EXCLUDED.payload,
    updated_at = EXCLUDED.updated_at
"""

_SELECT_BY_RUN = """
SELECT payload FROM pc_run_snapshots WHERE run_id = :run_id
"""

_SELECT_BY_SESSION = """
SELECT payload FROM pc_run_snapshots
WHERE session_id = :session_id
ORDER BY updated_at DESC
"""


def _jsonb_safe(value: object) -> object:
    """把 NUL 转成可见的 ``\\u0000`` 字面标记，供 PostgreSQL jsonb 存储。

    ``json.dumps(ensure_ascii=True)`` 会把真实 NUL 写成 JSON 转义 ``\\u0000``，
    但 jsonb 仍拒绝该转义。先替换为带反斜线的普通文本后，序列化结果为
    ``\\\\u0000``；读取后保留可见标记，不还原为数据库不接受的真实 NUL。
    """
    if isinstance(value, str):
        return value.replace("\x00", "\\u0000")
    if isinstance(value, dict):
        return {
            _jsonb_safe(key) if isinstance(key, str) else key: _jsonb_safe(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_jsonb_safe(item) for item in value]
    return value


class PostgresRunSnapshotStore:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        payload_parser: Callable[[str], RunSnapshotLike | None] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._payload_parser = payload_parser

    async def _init_schema(self) -> None:
        await apply_core_schema(self._session_factory)

    async def save(self, snapshot: RunSnapshotLike) -> None:
        await self._init_schema()
        run_id = snapshot.run_state.run_id
        session_id = snapshot.run_state.session_id
        if not run_id or not session_id:
            return
        now_ms = float(snapshot.created_at_epoch_ms) / 1000.0
        payload = json.dumps(_jsonb_safe(snapshot.model_dump(mode="json")), ensure_ascii=True)
        async with self._session_factory() as session:
            await session.execute(
                text(_UPSERT),
                {
                    "run_id": run_id,
                    "session_id": session_id,
                    "payload": payload,
                    "created_at": now_ms,
                    "updated_at": now_ms,
                },
            )
            await session.commit()

    async def load_latest(self, run_id: str) -> RunSnapshotLike | None:
        await self._init_schema()
        async with self._session_factory() as session:
            result = await session.execute(text(_SELECT_BY_RUN), {"run_id": run_id})
            row = result.first()
            if row is None:
                return None
            payload = row[0]
            return self._parse_payload(payload)

    async def list_for_session(self, session_id: str) -> tuple[RunSnapshotLike, ...]:
        await self._init_schema()
        async with self._session_factory() as session:
            result = await session.execute(text(_SELECT_BY_SESSION), {"session_id": session_id})
            snapshots: list[RunSnapshotLike] = []
            for row in result:
                payload = row[0]
                snapshot = self._parse_payload(payload)
                if snapshot is not None:
                    snapshots.append(snapshot)
            return tuple(snapshots)

    def _parse_payload(self, payload: object) -> RunSnapshotLike | None:
        """Parse a JSONB payload into a RunSnapshot using the injected parser."""
        if self._payload_parser is None:
            return None
        if isinstance(payload, str):
            return self._payload_parser(payload)
        if isinstance(payload, dict):
            return self._payload_parser(json.dumps(payload))
        return None
