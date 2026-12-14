"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.today_item_state import TodayItemState

_CONSTRAINT = "today_item_states_user_goal_company_kind_key"


async def list_for_user(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> dict[tuple[UUID, str], TodayItemState]:
    result = await db.execute(
        select(TodayItemState).where(
            TodayItemState.user_id == user_id, TodayItemState.goal_id == goal_id
        )
    )
    return {(row.company_id, row.kind): row for row in result.scalars().all()}


async def snooze(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, kind: str, until: datetime
) -> None:
    """A new snooze replaces an earlier done: the user changed their mind."""
    statement = insert(TodayItemState).values(
        user_id=user_id, goal_id=goal_id, company_id=company_id, kind=kind, snoozed_until=until
    )
    await db.execute(
        statement.on_conflict_do_update(
            constraint=_CONSTRAINT,
            set_={"snoozed_until": until, "done_at": None, "updated_at": func.now()},
            where=and_(TodayItemState.user_id == user_id, TodayItemState.goal_id == goal_id),
        )
    )
    await db.commit()


async def mark_done(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, kind: str
) -> None:
    statement = insert(TodayItemState).values(
        user_id=user_id, goal_id=goal_id, company_id=company_id, kind=kind, done_at=func.now()
    )
    await db.execute(
        statement.on_conflict_do_update(
            constraint=_CONSTRAINT,
            set_={"done_at": func.now(), "snoozed_until": None, "updated_at": func.now()},
            where=and_(TodayItemState.user_id == user_id, TodayItemState.goal_id == goal_id),
        )
    )
    await db.commit()


async def clear(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID, kind: str
) -> None:
    await db.execute(
        delete(TodayItemState).where(
            TodayItemState.user_id == user_id,
            TodayItemState.goal_id == goal_id,
            TodayItemState.company_id == company_id,
            TodayItemState.kind == kind,
        )
    )
    await db.commit()


async def clear_for_company(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, company_id: UUID
) -> None:
    """A stage change starts the company's items over; the caller commits."""
    await db.execute(
        delete(TodayItemState).where(
            TodayItemState.user_id == user_id,
            TodayItemState.goal_id == goal_id,
            TodayItemState.company_id == company_id,
        )
    )
