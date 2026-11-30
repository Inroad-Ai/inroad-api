"""Notification ids in paths are always checked against the token's user in
db/notifications.py; another user's id answers 404."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.notification import NotificationActionIn, NotificationPage, UnreadCount
from app.services import notifications as notifications_service

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


@router.get("", response_model=NotificationPage)
async def list_notifications(
    cursor: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=20, ge=1, le=notifications_service.MAX_PAGE_SIZE),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> NotificationPage:
    return await notifications_service.list_notifications(
        db, user_id=user_id, cursor=cursor, limit=limit
    )


@router.get("/unread-count", response_model=UnreadCount)
async def unread_count(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> UnreadCount:
    return await notifications_service.unread_count(db, user_id=user_id)


@router.post("/seen", response_model=UnreadCount)
async def mark_all_seen(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> UnreadCount:
    return await notifications_service.mark_all_seen(db, user_id=user_id)


@router.post("/{notification_id}/actions", status_code=status.HTTP_204_NO_CONTENT)
async def record_action(
    notification_id: UUID,
    body: NotificationActionIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> None:
    await notifications_service.record_action(
        db, user_id=user_id, notification_id=notification_id, action=body.action
    )
