"""消息中心契约。

公告与已读状态的读写接口定义在此（L0），具体 PostgreSQL 实现放在
``prismclaw.persistence.notification``（L1），路由只依赖本协议。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class NotificationRecord:
    """一条公告。``published_at`` 为 ISO 8601 字符串，时区由存储层归一。"""

    id: str
    title: str
    summary: str
    body: str
    icon: str
    published_at: str


class NotificationStoreProtocol(Protocol):
    async def list_page(
        self, user_id: str, *, limit: int, offset: int
    ) -> tuple[list[tuple[NotificationRecord, bool]], int, bool]:
        """返回 ``(本页条目+已读标记, 全量未读数, 是否还有下一页)``。"""
        ...

    async def mark_all_read(self, user_id: str) -> None:
        """把当前所有公告标记为该用户已读。"""
        ...
