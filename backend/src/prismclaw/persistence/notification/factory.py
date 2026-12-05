from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prismclaw.persistence.notification.store import PostgresNotificationStore
from prismclaw.schema.notification import NotificationStoreProtocol


def create_notification_store(
    session_factory: async_sessionmaker[AsyncSession],
) -> NotificationStoreProtocol:
    return PostgresNotificationStore(session_factory)
