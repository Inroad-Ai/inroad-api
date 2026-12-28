"""Every query filters by user_id: that filter is the authorization boundary."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.founder_customers.models.founder_reminder import (
    FounderNoticeState,
    FounderReminder,
)

_LIST_LIMIT = 500


async def list_reminders(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, done_since: datetime
) -> list[FounderReminder]:
    """Every open reminder and the ones done since `done_since`, soonest first."""
    rows = await db.execute(
        select(FounderReminder)
        .where(
            FounderReminder.user_id == user_id,
            FounderReminder.goal_id == goal_id,
            or_(FounderReminder.done_at.is_(None), FounderReminder.done_at >= done_since),
        )
        .order_by(FounderReminder.due_at, FounderReminder.created_at)
        .limit(_LIST_LIMIT)
    )
    return list(rows.scalars())


async def count_open(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> int:
    return await db.scalar(
        select(func.count())
        .select_from(FounderReminder)
        .where(
            FounderReminder.user_id == user_id,
            FounderReminder.goal_id == goal_id,
            FounderReminder.done_at.is_(None),
        )
    )


async def add(db: AsyncSession, *, values: dict[str, Any]) -> FounderReminder:
    reminder = FounderReminder(**values)
    db.add(reminder)
    await db.commit()
    await db.refresh(reminder)
    return reminder


async def change(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, reminder_id: UUID, values: dict[str, Any]
) -> FounderReminder | None:
    """None when the reminder is not this founder's."""
    statement = (
        update(FounderReminder)
        .where(
            FounderReminder.id == reminder_id,
            FounderReminder.user_id == user_id,
            FounderReminder.goal_id == goal_id,
        )
        .values(values)
        .returning(FounderReminder)
    )
    reminder = (
        await db.execute(statement, execution_options={"populate_existing": True})
    ).scalar_one_or_none()
    await db.commit()
    return reminder


async def remove(db: AsyncSession, *, user_id: UUID, goal_id: UUID, reminder_id: UUID) -> bool:
    found = await db.scalar(
        delete(FounderReminder)
        .where(
            FounderReminder.id == reminder_id,
            FounderReminder.user_id == user_id,
            FounderReminder.goal_id == goal_id,
        )
        .returning(FounderReminder.id)
    )
    await db.commit()
    return found is not None


async def notice_state(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> FounderNoticeState | None:
    return await db.scalar(
        select(FounderNoticeState)
        .where(FounderNoticeState.user_id == user_id, FounderNoticeState.goal_id == goal_id)
        .execution_options(populate_existing=True)
    )


async def save_notice_state(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, values: dict[str, Any]
) -> None:
    await db.execute(
        insert(FounderNoticeState)
        .values(user_id=user_id, goal_id=goal_id, **values)
        .on_conflict_do_update(
            index_elements=[FounderNoticeState.user_id, FounderNoticeState.goal_id], set_=values
        )
    )
    await db.commit()
