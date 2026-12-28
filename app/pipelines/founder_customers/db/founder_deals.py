"""Every query filters by user_id: that filter is the authorization boundary."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.person import Person
from app.pipelines.founder_customers.models.founder_contact import FounderContact
from app.pipelines.founder_customers.models.founder_deal import FounderDeal
from app.pipelines.meet_people.models.meet_people import Meeting

_LIST_LIMIT = 500


async def get_deal(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> FounderDeal | None:
    return await db.scalar(
        select(FounderDeal).where(
            FounderDeal.user_id == user_id, FounderDeal.person_id == person_id
        )
    )


async def upsert_deal(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    result: str,
    agreed: str | None,
    previous_stage: str,
    previous_company_stage: str | None,
    decided_at: datetime,
    lost_reason: str | None = None,
) -> FounderDeal:
    changes = {
        "result": result,
        "agreed": agreed,
        "previous_stage": previous_stage,
        "previous_company_stage": previous_company_stage,
        "decided_at": decided_at,
        "lost_reason": lost_reason,
    }
    statement = (
        insert(FounderDeal)
        .values(user_id=user_id, goal_id=goal_id, person_id=person_id, **changes)
        .on_conflict_do_update(
            index_elements=[FounderDeal.person_id],
            set_={**changes, "updated_at": func.now()},
            where=FounderDeal.user_id == user_id,
        )
        .returning(FounderDeal)
    )
    deal = (await db.execute(statement, execution_options={"populate_existing": True})).scalar_one()
    await db.commit()
    return deal


async def delete_deal(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> None:
    await db.execute(
        delete(FounderDeal).where(
            FounderDeal.user_id == user_id, FounderDeal.person_id == person_id
        )
    )
    await db.commit()


async def won_count(db: AsyncSession, *, user_id: UUID, goal_id: UUID, until: datetime) -> int:
    """Which customer this one was: the wins up to and including `until`."""
    return await db.scalar(
        select(func.count())
        .select_from(FounderDeal)
        .where(
            FounderDeal.user_id == user_id,
            FounderDeal.goal_id == goal_id,
            FounderDeal.result == "won",
            FounderDeal.decided_at <= until,
        )
    )


async def calls(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> list[tuple[UUID, Meeting | None, FounderDeal | None]]:
    """Every customer of the goal that has a call or a decision."""
    rows = await db.execute(
        select(Person.id, Meeting, FounderDeal)
        .join(FounderContact, FounderContact.person_id == Person.id)
        .outerjoin(Meeting, (Meeting.person_id == Person.id) & (Meeting.user_id == user_id))
        .outerjoin(
            FounderDeal, (FounderDeal.person_id == Person.id) & (FounderDeal.user_id == user_id)
        )
        .where(
            Person.user_id == user_id,
            Person.goal_id == goal_id,
            Meeting.id.is_not(None) | FounderDeal.id.is_not(None),
        )
        .order_by(Person.id)
        .limit(_LIST_LIMIT)
    )
    return [(person_id, meeting, deal) for person_id, meeting, deal in rows]
