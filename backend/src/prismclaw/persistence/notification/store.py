"""消息中心持久化 — PostgreSQL 实现。

SQLAlchemy Core（``Table`` + ``MetaData``）与 ``persistence/scheduler/store.py``
保持同一写法；表结构见 ``deploy/postgres/sql/init_postgres.sql``。

时间字段用 ``TIMESTAMPTZ``，读出后统一转成 ISO 8601 字符串交给前端，
避免前后端各自处理时区。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Column,
    DateTime,
    MetaData,
    String,
    Table,
    Text,
    func,
    literal,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from prismclaw.persistence.sql_runner import apply_core_schema
from prismclaw.schema.notification import NotificationRecord, NotificationStoreProtocol

_metadata = MetaData()

notifications = Table(
    "pc_notifications",
    _metadata,
    Column("id", String, primary_key=True),
    Column("title", String, nullable=False),
    Column("summary", Text, nullable=False),
    Column("body", Text, nullable=False),
    Column("icon", String, nullable=False, server_default=text("'sparkles'")),
    Column("published_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

notification_reads = Table(
    "pc_notification_reads",
    _metadata,
    Column("user_id", String, primary_key=True),
    Column("notification_id", String, primary_key=True),
    Column("read_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


async def init_schema(engine: AsyncEngine) -> None:
    await apply_core_schema(engine)


def _iso(value: datetime) -> str:
    return value.isoformat()


class PostgresNotificationStore(NotificationStoreProtocol):
    """公告读取 + 已读状态写入。

    读路径（列表 / 未读数）走单条 SQL 的 LEFT JOIN，避免「先查公告再查已读」
    两次往返；写路径只有「全部标记已读」一个操作。
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sf = session_factory

    async def list_page(
        self, user_id: str, *, limit: int, offset: int
    ) -> tuple[list[tuple[NotificationRecord, bool]], int, bool]:
        """返回 ``(本页条目+已读标记, 全量未读数, 是否还有下一页)``。

        多取一条判断 ``has_more``，与 /api/sessions 的分页口径一致。
        ``unread`` 单独用 COUNT 查全量，不能由本页推导 —— 否则翻页时角标会跳。
        """
        read_flag = notification_reads.c.notification_id.isnot(None).label("is_read")
        stmt = (
            select(notifications, read_flag)
            .select_from(
                notifications.outerjoin(
                    notification_reads,
                    (notification_reads.c.notification_id == notifications.c.id)
                    & (notification_reads.c.user_id == user_id),
                )
            )
            # 同一 published_at 的公告必须有稳定次序，否则 offset 翻页可能重复或漏条。
            .order_by(notifications.c.published_at.desc(), notifications.c.id.desc())
            .limit(limit + 1)
            .offset(offset)
        )
        unread_stmt = (
            select(func.count())
            .select_from(
                notifications.outerjoin(
                    notification_reads,
                    (notification_reads.c.notification_id == notifications.c.id)
                    & (notification_reads.c.user_id == user_id),
                )
            )
            .where(notification_reads.c.notification_id.is_(None))
        )
        async with self._sf() as s:
            rows = (await s.execute(stmt)).mappings().all()
            unread = int((await s.execute(unread_stmt)).scalar() or 0)

        has_more = len(rows) > limit
        if has_more:
            rows = rows[:limit]
        items = [
            (
                NotificationRecord(
                    id=r["id"],
                    title=r["title"],
                    summary=r["summary"],
                    body=r["body"],
                    icon=r["icon"],
                    published_at=_iso(r["published_at"]),
                ),
                bool(r["is_read"]),
            )
            for r in rows
        ]
        return items, unread, has_more

    async def mark_all_read(self, user_id: str) -> None:
        """把当前所有公告标记为该用户已读。

        用 ``INSERT ... SELECT ... ON CONFLICT DO NOTHING`` 一条语句完成，
        并发重复调用不会报主键冲突。
        """
        stmt = pg_insert(notification_reads).from_select(
            ["user_id", "notification_id"],
            select(literal(user_id), notifications.c.id).select_from(notifications),
        )
        stmt = stmt.on_conflict_do_nothing(
            index_elements=[notification_reads.c.user_id, notification_reads.c.notification_id]
        )
        async with self._sf() as s, s.begin():
            await s.execute(stmt)
