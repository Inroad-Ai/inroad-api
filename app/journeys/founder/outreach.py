"""A founder writes to one of their customers: the checks that belong to the
founder journey, then the saving in pipelines/founder_customers."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.journeys.founder import service
from app.pipelines.founder_customers.schemas.founder import Customer, FounderRun
from app.pipelines.founder_customers.schemas.outreach import FounderContactOut
from app.pipelines.founder_customers.services import outreach_contacts as contacts

_CUSTOMER_NOT_FOUND = AppError(
    "founder_customer_not_found", "We couldn't find that customer.", status_code=404
)
_LIST_CHANGED = AppError(
    "founder_customer_list_changed",
    "The list changed while the search ran. Open the company again and write from there.",
    status_code=409,
)
_STILL_CHECKING = AppError(
    "founder_customer_checking",
    "We are still checking this company. You can write to them in a moment.",
    status_code=409,
)


def _moving(run: FounderRun) -> bool:
    """A running search that already shows what it found: its numbers can
    change between two reads."""
    return run.status in ("pending", "running") and any(
        run.run_id in customer.found_in for customer in run.customers
    )


def _by_rank(run: FounderRun, rank: int) -> Customer | None:
    return next((item for item in run.customers if item.rank == rank), None)


def _by_name(run: FounderRun, rank: int, name: str) -> Customer | None:
    """The customer at `rank` when the name agrees and no other has it; else
    the only customer with that name. Two with the same name: none."""
    folded = name.casefold()
    named = [item for item in run.customers if item.name.casefold() == folded]
    if len(named) == 1:
        return named[0]
    at_rank = _by_rank(run, rank)
    if named and at_rank in named and not _moving(run):
        return at_rank
    return None


def _chosen(
    lists: list[FounderRun], *, rank: int, name: str | None, company_key: str | None
) -> tuple[Customer, FounderRun]:
    """The customer the page showed. `lists` holds the run the page named and
    the product's latest run, whose list the page shows while a new search
    runs. A company key matches one company exactly. A name is matched only
    when it is not shared. A rank alone is trusted only when both lists agree
    on it and neither is still changing, so it never picks another company."""
    if company_key:
        for run in lists:
            for item in run.customers:
                if contacts.customer_key(item) == company_key:
                    return item, run
        raise _CUSTOMER_NOT_FOUND
    if name:
        for run in reversed(lists):
            found = _by_name(run, rank, name)
            if found is not None:
                return found, run
        raise _CUSTOMER_NOT_FOUND
    at_rank = [_by_rank(run, rank) for run in lists]
    keys = {contacts.customer_key(item) for item in at_rank if item is not None}
    if not keys:
        raise _CUSTOMER_NOT_FOUND
    if len(keys) > 1 or None in at_rank or any(_moving(run) for run in lists):
        raise _LIST_CHANGED
    customer = at_rank[0]
    assert customer is not None
    return customer, lists[0]


async def start_contact(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    product_id: UUID,
    run_id: UUID,
    rank: int,
    name: str | None = None,
    company_key: str | None = None,
) -> FounderContactOut:
    asked = await service.get_run(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, run_id=run_id
    )
    latest = await service.get_latest_run(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id
    )
    lists = [asked] if latest.run_id == asked.run_id else [asked, latest]
    customer, run = _chosen(
        lists,
        rank=rank,
        name=(name or "").strip() or None,
        company_key=(company_key or "").strip() or None,
    )
    if customer.checking:
        raise _STILL_CHECKING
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
