"""Opportunity notifications as the user sees them. Rows arrive from
services/opportunity_sync.py; everything here is scoped to one user."""

from __future__ import annotations

import base64
import binascii
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import notifications as notifications_db
from app.models.notification import Notification
from app.schemas.notification import (
    NotificationAction,
    NotificationEvidence,
    NotificationOut,
    NotificationPage,
    UnreadCount,
)

MAX_PAGE_SIZE = 50
_NOT_FOUND = AppError("notification_not_found", "Notification not found", status_code=404)
_BAD_CURSOR = AppError("invalid_cursor", "The cursor is not one this API issued", status_code=422)


def encode_cursor(created_at: datetime, notification_id: UUID) -> str:
    raw = f"{created_at.isoformat()}|{notification_id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        at, notification_id = raw.split("|")
        position = datetime.fromisoformat(at), UUID(notification_id)
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise _BAD_CURSOR from None
    if position[0].tzinfo is None:
        raise _BAD_CURSOR
    return position


def _to_out(row: Notification) -> NotificationOut:
    return NotificationOut(
        id=row.id,
        domain=row.domain,
        kind=row.kind,
        signal_type=row.signal_type,
        provider=row.provider,
        title=row.title,
        url=row.url,
        excerpt=row.excerpt,
        event_start=row.event_start,
        reasons=list(row.reasons),
        intent=row.intent,
        evidence=[NotificationEvidence.model_validate(item) for item in row.evidence or []],
        created_at=row.created_at,
        unread=row.seen_at is None,
        opened_at=row.opened_at,
        researched_at=row.researched_at,
    )


async def list_notifications(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, cursor: str | None, limit: int
) -> NotificationPage:
    before = decode_cursor(cursor) if cursor else None
    rows = await notifications_db.list_page(
        db, user_id=user_id, before=before, limit=limit, goal_id=goal_id
    )
    last = rows[-1] if len(rows) == limit else None
    return NotificationPage(
        items=[_to_out(row) for row in rows],
        next_cursor=encode_cursor(last.created_at, last.id) if last else None,
        unread_count=await notifications_db.unread_count(db, user_id=user_id, goal_id=goal_id),
    )


async def unread_count(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> UnreadCount:
    return UnreadCount(
        unread_count=await notifications_db.unread_count(db, user_id=user_id, goal_id=goal_id)
    )


async def mark_all_seen(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> UnreadCount:
    await notifications_db.mark_all_seen(db, user_id=user_id, goal_id=goal_id)
    await db.commit()
    return await unread_count(db, user_id=user_id, goal_id=goal_id)


async def record_action(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    notification_id: UUID,
    action: NotificationAction,
) -> None:
    """Also marks it seen. Forwarded to inroad-intelligence by the next sync,
    where a dismissal stops that company being matched for this user."""
    found = await notifications_db.record_action(
        db, user_id=user_id, notification_id=notification_id, action=action.value, goal_id=goal_id
    )
    if not found:
        raise _NOT_FOUND
    await db.commit()
