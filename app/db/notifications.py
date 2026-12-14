"""No RLS backstop on this database, so every query here that serves a user
filters by user_id explicitly. all_pending_feedback is the sync job's
cross-user read and is named for it."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notification import Notification

# The user's actions, in the order they can happen; seen is implied by any.
ACTION_COLUMNS = {
    "seen": Notification.seen_at,
    "opened": Notification.opened_at,
    "researched": Notification.researched_at,
    "dismissed": Notification.dismissed_at,
}


async def add(db: AsyncSession, *, values: dict[str, Any]) -> bool:
    """False when the user already has this match."""
    statement = (
        insert(Notification)
        .values(**values)
        .on_conflict_do_nothing(constraint="notifications_user_goal_match_key")
        .returning(Notification.id)
    )
    return await db.scalar(statement) is not None


async def list_page(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> list[Notification]:
    """Newest first, dismissed ones left out."""
    query = select(Notification).where(
        Notification.user_id == user_id,
        Notification.goal_id == goal_id,
        Notification.dismissed_at.is_(None),
    )
    if before is not None:
        query = query.where(tuple_(Notification.created_at, Notification.id) < tuple_(*before))
    query = query.order_by(Notification.created_at.desc(), Notification.id.desc()).limit(limit)
    return list((await db.execute(query)).scalars())


async def unread_count(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> int:
    query = select(func.count()).where(
        Notification.user_id == user_id,
        Notification.goal_id == goal_id,
        Notification.seen_at.is_(None),
        Notification.dismissed_at.is_(None),
    )
    return int(await db.scalar(query) or 0)


async def mark_all_seen(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> None:
    await db.execute(
        update(Notification)
        .where(
            Notification.user_id == user_id,
            Notification.goal_id == goal_id,
            Notification.seen_at.is_(None),
        )
        .values(seen_at=func.now(), feedback_version=Notification.feedback_version + 1)
    )


async def record_action(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, notification_id: UUID, action: str
) -> bool:
    """Keeps the first time of each action. False when the notification is
    not this user's."""
    column = ACTION_COLUMNS[action]
    statement = (
        update(Notification)
        .where(
            Notification.id == notification_id,
            Notification.user_id == user_id,
            Notification.goal_id == goal_id,
        )
        .values(
            {
                column: func.coalesce(column, func.now()),
                Notification.seen_at: func.coalesce(Notification.seen_at, func.now()),
                Notification.feedback_version: Notification.feedback_version + 1,
            }
        )
        .returning(Notification.id)
    )
    return await db.scalar(statement) is not None


async def all_pending_feedback(db: AsyncSession, *, limit: int) -> list[Notification]:
    """Notifications with an action not yet forwarded to intelligence."""
    query = (
        select(Notification)
        .where(Notification.feedback_version > Notification.feedback_synced_version)
        .order_by(Notification.id)
        .limit(limit)
    )
    return list((await db.execute(query)).scalars())


async def mark_feedback_synced(
    db: AsyncSession, *, user_id: UUID, notification_id: UUID, version: int
) -> None:
    """Records the version that was forwarded; an action that landed since
    keeps the row pending."""
    await db.execute(
        update(Notification)
        .where(Notification.id == notification_id, Notification.user_id == user_id)
        .values(feedback_synced_version=version)
    )
