"""One goal's choosing rules and introduction. Every query filters by user_id."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.person import Person
from app.pipelines.meet_people.models.meet_people import MeetPeoplePreferences


async def get_preferences(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> MeetPeoplePreferences | None:
    return await db.scalar(
        select(MeetPeoplePreferences).where(
            MeetPeoplePreferences.user_id == user_id, MeetPeoplePreferences.goal_id == goal_id
        )
    )


async def save_preferences(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, values: dict[str, Any]
) -> None:
    """Does not commit."""
    await db.execute(
        insert(MeetPeoplePreferences)
        .values(user_id=user_id, goal_id=goal_id, **values)
        .on_conflict_do_update(
            index_elements=[MeetPeoplePreferences.goal_id],
            set_={**values, "updated_at": func.now()},
            where=MeetPeoplePreferences.user_id == user_id,
        )
    )


async def set_ranks(db: AsyncSession, *, user_id: UUID, ranks: dict[UUID, int | None]) -> None:
    """Does not commit."""
    for person_id, rank in ranks.items():
        await db.execute(
            update(Person)
            .where(Person.id == person_id, Person.user_id == user_id)
            .values(rank_score=rank)
            .execution_options(synchronize_session="fetch")
        )
