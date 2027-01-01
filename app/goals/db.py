"""No RLS backstop on this database, so every query here filters by user_id
(and goal id where it names one). That filter is the authorization boundary."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, delete, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal


def is_active(goal_id: Any) -> ColumnElement[bool]:
    """For a query on rows that belong to a goal: a paused or done goal's wait."""
    return exists().where(Goal.id == goal_id, Goal.status == "active")


async def lock_user_goals(db: AsyncSession, *, user_id: UUID) -> None:
    """Serialises goal creation and resume for one user until the transaction
    ends, so two requests cannot both pass the cap check."""
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(str(user_id), 0))))


async def list_goals(db: AsyncSession, *, user_id: UUID) -> list[Goal]:
    result = await db.execute(
        select(Goal)
        .where(Goal.user_id == user_id)
        .order_by(Goal.priority.asc(), Goal.created_at.asc())
    )
    return list(result.scalars().all())


async def users_with_active_goals(db: AsyncSession) -> list[UUID]:
    """Every user with an active goal: for system jobs only, never a request."""
    result = await db.execute(
        select(Goal.user_id).where(Goal.status == "active").distinct().order_by(Goal.user_id)
    )
    return list(result.scalars().all())


async def get_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Goal | None:
    result = await db.execute(select(Goal).where(Goal.user_id == user_id, Goal.id == goal_id))
    return result.scalar_one_or_none()


async def count_active(db: AsyncSession, *, user_id: UUID) -> int:
    result = await db.execute(
        select(func.count())
        .select_from(Goal)
        .where(Goal.user_id == user_id, Goal.status == "active")
    )
    return int(result.scalar_one())


async def find_duplicate(
    db: AsyncSession, *, user_id: UUID, journey: str, title: str, excluding: UUID | None = None
) -> Goal | None:
    statement = select(Goal).where(
        Goal.user_id == user_id,
        Goal.journey == journey,
        func.lower(Goal.title) == title.lower(),
        Goal.status != "done",
    )
    if excluding is not None:
        statement = statement.where(Goal.id != excluding)
    result = await db.execute(statement.limit(1))
    return result.scalar_one_or_none()


async def create_goal(
    db: AsyncSession, *, user_id: UUID, journey: str, title: str, intent: dict[str, Any]
) -> Goal:
    # A new goal goes after the ones the person already ordered.
    last = await db.scalar(select(func.max(Goal.priority)).where(Goal.user_id == user_id))
    goal = Goal(
        user_id=user_id, journey=journey, title=title, intent=intent, priority=(last or 0) + 1
    )
    db.add(goal)
    await db.commit()
    await db.refresh(goal)
    return goal


async def update_goal(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, values: dict[str, Any]
) -> Goal | None:
    result = await db.execute(
        update(Goal)
        .where(Goal.user_id == user_id, Goal.id == goal_id)
        .values(**values, updated_at=func.now())
        .returning(Goal)
    )
    goal = result.scalar_one_or_none()
    await db.commit()
    if goal is not None:
        await db.refresh(goal)
    return goal


async def delete_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> bool:
    result = await db.execute(delete(Goal).where(Goal.user_id == user_id, Goal.id == goal_id))
    await db.commit()
    return result.rowcount > 0


async def set_priorities(db: AsyncSession, *, user_id: UUID, ordered_ids: list[UUID]) -> int:
    """Renumbers all of the user's goals in one locked pass: the listed ones
    first in the order given, the rest after them in their current order."""
    await lock_user_goals(db, user_id=user_id)
    current = await list_goals(db, user_id=user_id)
    by_id = {g.id: g for g in current}
    listed = [by_id[i] for i in dict.fromkeys(ordered_ids) if i in by_id]
    rest = [g for g in current if g not in listed]
    for position, goal in enumerate([*listed, *rest], start=1):
        goal.priority = position
    await db.commit()
    return len(listed)
