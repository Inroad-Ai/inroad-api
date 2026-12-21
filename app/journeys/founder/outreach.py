"""A founder writes to one of their customers: the checks that belong to the
founder journey, then the saving in pipelines/founder_customers."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.journeys.founder import service
from app.pipelines.founder_customers.schemas.outreach import FounderContactOut
from app.pipelines.founder_customers.services import outreach_contacts as contacts

_CUSTOMER_NOT_FOUND = AppError(
    "founder_customer_not_found", "We couldn't find that customer.", status_code=404
)


async def start_contact(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, run_id: UUID, rank: int
) -> FounderContactOut:
    run = await service.get_run(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, run_id=run_id
    )
    customer = next((item for item in run.customers if item.rank == rank), None)
    if customer is None:
        raise _CUSTOMER_NOT_FOUND
    contact = await contacts.save_customer(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product_id,
        customer=customer,
        competitors=run.competitors,
    )
    return await contacts.contact_out(db, user_id=user_id, goal_id=goal_id, contact=contact)


async def list_contacts(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> list[FounderContactOut]:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    return await contacts.list_contacts(db, user_id=user_id, goal_id=goal_id)


async def set_email(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, email: str
) -> FounderContactOut:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    contact = await contacts.set_typed_email(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, email=email
    )
    return await contacts.contact_out(db, user_id=user_id, goal_id=goal_id, contact=contact)
