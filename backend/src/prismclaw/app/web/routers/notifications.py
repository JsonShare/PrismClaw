"""消息中心 API — 公告列表与已读状态。

端点:
  GET  /api/notifications            分页列出公告（含已读标记与未读数）
  POST /api/notifications/read-all   全部标记已读

公告内容与已读状态都存 PostgreSQL（``pc_notifications`` /
``pc_notification_reads``），多实例部署下任意 worker 读到的未读数一致。
初始公告由 ``001_core.sql`` 的 seed 语句写入，之后数据库是唯一事实源。
"""

from __future__ import annotations

from typing import cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from prismclaw.app.auth.auth import get_current_user
from prismclaw.app.web.deps import get_web_deps
from prismclaw.schema.notification import NotificationStoreProtocol

notifications_router = APIRouter(prefix="/notifications", tags=["notifications"])


class NotificationItem(BaseModel):
    id: str
    title: str
    summary: str
    body: str
    icon: str
    published_at: str
    read: bool


class NotificationListResponse(BaseModel):
    items: list[NotificationItem]
    unread: int
    has_more: bool = False


class ReadAllResponse(BaseModel):
    unread: int = 0


def _store(request: Request) -> NotificationStoreProtocol:
    """取消息中心 store；未初始化时 503（与 scheduler 路由同一口径）。"""
    store = getattr(get_web_deps(request), "notification_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="Notification store not available")
    return cast(NotificationStoreProtocol, store)


@notifications_router.get("", response_model=NotificationListResponse)
async def list_notifications(
    request: Request,
    user_id: str = Depends(get_current_user),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> NotificationListResponse:
    """分页返回公告。

    ``unread`` 始终是**全量**未读数（不是本页的），否则前端角标会随翻页跳动。
    """
    rows, unread, has_more = await _store(request).list_page(
        user_id, limit=limit, offset=offset
    )
    return NotificationListResponse(
        items=[
            NotificationItem(
                id=rec.id,
                title=rec.title,
                summary=rec.summary,
                body=rec.body,
                icon=rec.icon,
                published_at=rec.published_at,
                read=is_read,
            )
            for rec, is_read in rows
        ],
        unread=unread,
        has_more=has_more,
    )


@notifications_router.post("/read-all", response_model=ReadAllResponse)
async def mark_all_read(
    request: Request,
    user_id: str = Depends(get_current_user),
) -> ReadAllResponse:
    await _store(request).mark_all_read(user_id)
    return ReadAllResponse()
