"""Companies a founder said are not a fit: which ones, and stopping the email
still on its way to them. Names are compared without case, the way the search's
leave-out list reads them."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.pipeline_run import PipelineRun
from app.outreach_auto import queue
from app.pipelines.founder_customers.db import founder_contacts as contacts_db
from app.pipelines.founder_customers.db import founder_products as products_db
from app.pipelines.founder_customers.schemas.founder import NotAFit


async def _of_product(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> list[NotAFit]:
    product = await products_db.get_product(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id
    )
    if product is None:
        return []
    return [NotAFit.model_validate(left) for left in product.intent.get("not_a_fit") or []]


async def of_run(db: AsyncSession, *, user_id: UUID, run: PipelineRun) -> list[NotAFit]:
    """The list of the product a search was for. A search from before products
    had rows names none."""
    try:
        product_id = UUID(run.subject or "")
    except ValueError:
        return []
    if run.goal_id is None:
        return []
    return await _of_product(db, user_id=user_id, goal_id=run.goal_id, product_id=product_id)


async def is_left_out(db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID) -> bool:
    contact = await contacts_db.get_by_person(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    if contact is None:
        return False
    name = str(contact.customer.get("name") or "").casefold()
    listed = await _of_product(db, user_id=user_id, goal_id=goal_id, product_id=contact.product_id)
    return any(left.name.casefold() == name for left in listed)


async def stop_queued(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, name: str
) -> None:
    """Cancels every email waiting to go to this company for this product."""
    rows = await contacts_db.list_rows(db, user_id=user_id, goal_id=goal_id)
    people = {
        person.id
        for contact, person, _ in rows
        if contact.product_id == product_id
        and str(contact.customer.get("name") or "").casefold() == name.casefold()
    }
    if not people:
        return
    for draft, person, _, _ in await queue.list_queued(db, user_id=user_id):
        if person.id in people:
            await queue.cancel_one(db, user_id=user_id, draft_id=draft.id)
