"""What inroad-agents' Market Mapper works from for a founder goal: the
product the brief was last asked for, its customer types and that product's
latest customer search, with the proof quotes the search read. No user
details."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.goals import service as goals_service
from app.journeys.founder import service as founder_service
from app.journeys.founder.schemas import FounderIntent
from app.utils.domain import normalize_domain

_NOT_FOUNDER = AppError("not_a_founder_goal", "This is not a founder goal.", status_code=422)
_MAX_CUSTOMERS = 30


async def choose_product(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> None:
    await founder_service.mark_brief_requested(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id
    )


async def _works_with_pages(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID
) -> list[dict[str, str]]:
    """The page on the founder's own site that names each tool the product
    works with. Tools typed in by hand have none."""
    try:
        read = await founder_service.get_latest_product_read(
            db, user_id=user_id, goal_id=goal_id, product_id=product_id
        )
    except AppError:  # their site was never read
        return []
    found = read.product.works_with if read.product else []
    return [{"name": w.value, "quote": w.quote, "url": w.url} for w in found if w.quote and w.url]


async def brief_input(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> dict[str, Any]:
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.journey != "founder":
        raise _NOT_FOUNDER
    chosen = await founder_service.brief_product(db, user_id=user_id, goal_id=goal_id)
    intent = FounderIntent.model_validate(chosen.intent if chosen else {})
    product = intent.product
    customers, competitors, works_with_pages = [], [], []
    if chosen is not None:
        works_with_pages = await _works_with_pages(
            db, user_id=user_id, goal_id=goal_id, product_id=chosen.id
        )
        try:
            run = await founder_service.get_latest_run(
                db, user_id=user_id, goal_id=goal_id, product_id=chosen.id
            )
            customers, competitors = run.customers, run.competitors
        except AppError:  # no search yet: the brief says so rather than failing
            pass
    return {
        "product": {
            "name": product.name if product else goal.title,
            "one_liner": product.one_liner if product else None,
            "category": product.category if product else None,
            "works_with": list(product.works_with) if product else [],
            "works_with_pages": works_with_pages,
            "features": list(product.features)[:10] if product else [],
        },
        "customer_types": [
            {"name": t.name, "buyer_titles": list(t.buyer_titles)} for t in intent.customer_types
        ],
        "customers": [
            {
                "name": c.name,
                "domain": normalize_domain(c.url) if c.url else None,
                "customer_type": c.customer_type,
                "why": c.why,
                "found_by": c.found_by,
                "proof": [{"quote": p.quote, "url": p.url} for p in c.proof[:3]],
                "buyer": (
                    {"name": c.contact.person.name, "title": c.contact.person.title}
                    if c.contact.person
                    else None
                ),
            }
            for c in customers[:_MAX_CUSTOMERS]
        ],
        "competitors": [
            {"name": c.name, "website": c.website, "about": c.about} for c in competitors
        ],
    }
