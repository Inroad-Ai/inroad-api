"""No RLS backstop on this database, so every query here filters by user_id
and goal_id explicitly. That filter is the authorization boundary."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.pipelines.founder_customers.models.founder_contact import FounderContact
from app.pipelines.founder_customers.models.founder_product import FounderProduct


async def get_by_key(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, customer_key: str
) -> FounderContact | None:
    result = await db.execute(
        select(FounderContact).where(
            FounderContact.user_id == user_id,
            FounderContact.goal_id == goal_id,
            FounderContact.product_id == product_id,
            FounderContact.customer_key == customer_key,
        )
    )
    return result.scalar_one_or_none()


async def list_by_keys(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, customer_keys: list[str]
) -> list[FounderContact]:
    if not customer_keys:
        return []
    result = await db.execute(
        select(FounderContact).where(
            FounderContact.user_id == user_id,
            FounderContact.goal_id == goal_id,
            FounderContact.product_id == product_id,
            FounderContact.customer_key.in_(customer_keys),
        )
    )
    return list(result.scalars().all())


async def get_by_person(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID
) -> FounderContact | None:
    result = await db.execute(
        select(FounderContact).where(
            FounderContact.user_id == user_id,
            FounderContact.goal_id == goal_id,
            FounderContact.person_id == person_id,
        )
    )
    return result.scalar_one_or_none()


async def list_rows(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID | None = None
) -> list[tuple[FounderContact, Person, str]]:
    """Every contact of the goal with its person and product name, newest
    first, in one query."""
    product_name = FounderProduct.intent["product"]["name"].astext
    statement = (
        select(FounderContact, Person, product_name)
        .join(Person, Person.id == FounderContact.person_id)
        .join(FounderProduct, FounderProduct.id == FounderContact.product_id)
        .where(FounderContact.user_id == user_id, FounderContact.goal_id == goal_id)
    )
    if person_id is not None:
        statement = statement.where(FounderContact.person_id == person_id)
    result = await db.execute(
        statement.order_by(FounderContact.created_at.desc(), FounderContact.id.desc())
    )
    return [(contact, person, name or "") for contact, person, name in result.all()]


async def drafts_by_person(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_ids: list[UUID]
) -> dict[UUID, list[OutreachDraft]]:
    if not person_ids:
        return {}
    result = await db.execute(
        select(OutreachDraft)
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.goal_id == goal_id,
            OutreachDraft.person_id.in_(person_ids),
        )
        .order_by(OutreachDraft.sequence_index.asc(), OutreachDraft.channel.asc())
    )
    grouped: dict[UUID, list[OutreachDraft]] = {}
    for draft in result.scalars().all():
        grouped.setdefault(draft.person_id, []).append(draft)
    return grouped


async def has_sent(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> bool:
    result = await db.execute(
        select(OutreachDraft.id)
        .where(
            OutreachDraft.user_id == user_id,
            OutreachDraft.person_id == person_id,
            OutreachDraft.sent_at.is_not(None),
        )
        .limit(1)
    )
    return result.first() is not None


def new_contact(
    *,
    user_id: UUID,
    goal_id: UUID,
    product_id: UUID,
    person_id: UUID,
    customer_key: str,
    customer: dict[str, Any],
    competitors: list[dict[str, Any]],
) -> FounderContact:
    return FounderContact(
        user_id=user_id,
        goal_id=goal_id,
        product_id=product_id,
        person_id=person_id,
        customer_key=customer_key,
        customer=customer,
        competitors=competitors,
        created_at=datetime.now(UTC),
    )
