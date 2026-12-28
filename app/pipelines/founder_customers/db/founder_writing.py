from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outreach_edit import OutreachEdit
from app.models.person import Person
from app.pipelines.founder_customers.models.founder_writing import FounderWriting


async def get(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> FounderWriting | None:
    return await db.scalar(
        select(FounderWriting).where(
            FounderWriting.goal_id == goal_id, FounderWriting.user_id == user_id
        )
    )


async def save(db: AsyncSession, *, user_id: UUID, goal_id: UUID, values: dict[str, Any]) -> None:
    """Writes only the columns in `values`, keeping the others."""
    statement = insert(FounderWriting).values(user_id=user_id, goal_id=goal_id, **values)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[FounderWriting.goal_id],
            set_={**values, "updated_at": func.now()},
            where=FounderWriting.user_id == user_id,
        )
    )
    await db.commit()
    row = await get(db, user_id=user_id, goal_id=goal_id)
    if row is not None:
        await db.refresh(row)


async def edits(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> list[OutreachEdit]:
    """The founder's changes to drafts for this goal's people, newest first."""
    rows = await db.scalars(
        select(OutreachEdit)
        .join(Person, Person.id == OutreachEdit.person_id)
        .where(OutreachEdit.user_id == user_id, Person.goal_id == goal_id)
        .order_by(OutreachEdit.created_at.desc(), OutreachEdit.id)
    )
    return list(rows)
