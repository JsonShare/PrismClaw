"""消息中心契约（公告 + 已读状态）。"""

from prismclaw.schema.notification.notification import (
    NotificationRecord,
    NotificationStoreProtocol,
)

__all__ = ["NotificationRecord", "NotificationStoreProtocol"]
