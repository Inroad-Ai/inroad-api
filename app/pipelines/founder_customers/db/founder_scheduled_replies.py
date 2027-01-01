"""No RLS backstop on this database, so every query a founder causes filters by
user_id. The one exception says so: the cron's sweep for users with a send due."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.goals.db import is_active
from app.pipelines.founder_customers.models.founder_scheduled_reply import FounderScheduledReply

Row = FounderScheduledReply


async def get(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> Row | None:
    return await db.scalar(
        select(Row)
        .where(Row.user_id == user_id, Row.person_id == person_id)
        .execution_options(populate_existing=True)
    )


async def list_for_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> list[Row]:
    result = await db.scalars(
        select(Row)
        .where(Row.user_id == user_id, Row.goal_id == goal_id)
        .execution_options(populate_existing=True)
    )
    return list(result)


async def remove(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> bool:
    """Does not commit."""
    result = await db.execute(delete(Row).where(Row.user_id == user_id, Row.person_id == person_id))
    return bool(result.rowcount)


async def users_due(db: AsyncSession, *, now: datetime, claimed_before: datetime) -> list[UUID]:
    """Across all users, ids only: who has a reply due in an active goal, or a
    send that never ended."""
    result = await db.scalars(
        select(Row.user_id)
        .where(
            Row.scheduled_for.is_not(None),
            or_(
                and_(
                    Row.claimed_at.is_(None),
                    Row.scheduled_for <= now,
                    is_active(Row.goal_id),
                ),
                Row.claimed_at < claimed_before,
            ),
        )
        .distinct()
    )
    return list(result)


async def next_due(db: AsyncSession, *, user_id: UUID, now: datetime) -> Row | None:
    return await db.scalar(
        select(Row)
        .where(
            Row.user_id == user_id,
            Row.scheduled_for <= now,
            Row.claimed_at.is_(None),
            is_active(Row.goal_id),
        )
        .order_by(Row.scheduled_for)
        .limit(1)
        .execution_options(populate_existing=True)
    )


async def claim(
    db: AsyncSession, *, user_id: UUID, row_id: UUID, planned: datetime, now: datetime
) -> bool:
    """Takes this send for one worker, committed before anything leaves."""
    claimed = await db.scalar(
        update(Row)
        .where(
            Row.id == row_id,
            Row.user_id == user_id,
            Row.scheduled_for == planned,
            Row.claimed_at.is_(None),
            is_active(Row.goal_id),
        )
        .values(claimed_at=now)
        .returning(Row.id)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    return claimed is not None


async def set_state(
    db: AsyncSession, *, user_id: UUID, row_id: UUID, values: dict[str, Any]
) -> None:
    """Does not commit."""
    await db.execute(
        update(Row)
        .where(Row.id == row_id, Row.user_id == user_id)
        .values(**values)
        .execution_options(synchronize_session=False)
    )


async def fail_stale_claims(
    db: AsyncSession, *, user_id: UUID, claimed_before: datetime, reason: str
) -> None:
    """A send that was claimed and never finished is not tried again."""
    await db.execute(
        update(Row)
        .where(Row.user_id == user_id, Row.claimed_at < claimed_before)
        .values(scheduled_for=None, claimed_at=None, send_error=reason)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
