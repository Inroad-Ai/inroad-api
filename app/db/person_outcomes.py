"""No RLS backstop on this database, so every query here filters by user_id
explicitly. That filter is the authorization boundary, not a convenience."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.person import Person as PersonModel
from app.models.person_outcome import PersonOutcome


async def insert_outcome(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person: PersonModel,
    outcome: str,
    email_status: str | None,
    was_primary: bool = False,
) -> PersonOutcome:
    """Logs the outcome with the person's source and pick as they are now.
    `email_status` is what the status was before the outcome changed it;
    `was_primary` whether the person was the company's primary contact.
    Does not commit."""
    row = PersonOutcome(
        person_id=person.id,
        user_id=user_id,
        goal_id=goal_id,
        outcome=outcome,
        source=person.source,
        email_status=email_status,
        email_provider=person.email_provider,
        contact_rank=person.contact_rank,
        contact_fallback=person.contact_fallback,
        was_primary=was_primary,
    )
    db.add(row)
    await db.flush()
    return row


async def latest_outcome(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, outcome: str
) -> PersonOutcome | None:
    result = await db.execute(
        select(PersonOutcome)
        .where(
            PersonOutcome.user_id == user_id,
            PersonOutcome.goal_id == goal_id,
            PersonOutcome.person_id == person_id,
            PersonOutcome.outcome == outcome,
        )
        .order_by(PersonOutcome.created_at.desc(), PersonOutcome.id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()
