"""What inroad-agents' Market Mapper works from for a founder goal: the
product, its customer types and the latest customer search, with the proof
quotes the search read. No user details."""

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


async def brief_input(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> dict[str, Any]:
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.journey != "founder":
        raise _NOT_FOUNDER
    intent = FounderIntent.model_validate(goal.intent or {})
    product = intent.product
    try:
        run = await founder_service.get_latest_run(db, user_id=user_id, goal_id=goal_id)
        customers, competitors = run.customers, run.competitors
    except AppError:  # no search yet: the brief says so rather than failing
        customers, competitors = [], []
    return {
        "product": {
            "name": product.name if product else goal.title,
            "one_liner": product.one_liner if product else None,
            "category": product.category if product else None,
            "works_with": list(product.works_with) if product else [],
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
