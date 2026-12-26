"""When a search is saved, the first message to its best few customers is
written ahead, so the writer opens with a draft instead of a long wait.
Nothing is saved as a draft and nothing is sent: the text waits in
outreach_founder_ready until the founder opens that customer."""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.arq_pool import get_arq_pool
from app.core.errors import AppError
from app.core.llm.base import BaseLLMProvider, LLMError
from app.pipelines.founder_customers.db import founder_contacts as contacts_db
from app.pipelines.founder_customers.db import founder_products as products_db
from app.pipelines.founder_customers.schemas.founder import Customer, FounderRun
from app.pipelines.founder_customers.services.outreach_contacts import (
    customer_key,
    listing_competitors,
)
from app.services import outreach as outreach_service
from app.services import outreach_founder, outreach_founder_ready
from app.services import profile as profile_service

logger = logging.getLogger(__name__)

JOB = "write_ahead_job"
# Each is one model call, paid whether or not the founder writes to them.
TOP = 3


async def queue(run_id: UUID, user_id: UUID) -> None:
    """Best effort: without it the writer still drafts on open, only slower."""
    try:
        await get_arq_pool().enqueue_job(JOB, str(run_id), str(user_id), _job_id=f"{JOB}:{run_id}")
    except Exception:  # noqa: BLE001 - a missed write-ahead only costs time later
        logger.warning("write-ahead not queued for run %s", run_id, exc_info=True)


async def _waiting(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, view: FounderRun
) -> list[Customer]:
    """The run's own best customers the founder has not started to write to."""
    own = sorted((c for c in view.customers if view.run_id in c.found_in), key=lambda c: c.rank)
    waiting: list[Customer] = []
    for customer in own[:TOP]:
        started = await contacts_db.get_by_key(
            db,
            user_id=user_id,
            goal_id=goal_id,
            product_id=product_id,
            customer_key=customer_key(customer),
        )
        if started is None:
            waiting.append(customer)
    return waiting


async def write_ahead(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    product_id: UUID,
    view: FounderRun,
    provider: BaseLLMProvider,
) -> int:
    """How many messages were written for the saved search `view`. Safe to run
    twice: a customer with a ready message for the same facts is not written again."""
    product = await products_db.get_product(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id
    )
    intent = (product.intent if product else None) or {}
    if not intent.get("product"):
        return 0
    profile = await profile_service.get_profile(db, user_id=user_id)
    written = 0
    for customer in await _waiting(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, view=view
    ):
        ready = await outreach_founder_ready.find(user_id, product_id, customer)
        site = ready.site if ready is not None else await outreach_founder.read_site(customer)
        facts = outreach_founder.facts_of(
            intent,
            profile,
            customer,
            listing_competitors(customer, view.competitors),
            product_id=product_id,
            site=site,
        )
        sign = outreach_founder_ready.fingerprint(facts)
        if ready is not None and ready.fingerprint == sign:
            continue
        try:
            drafted = await outreach_service.write_first_founder_message(provider, facts)
        except LLMError:
            logger.warning("write-ahead stopped for run %s: model refused", view.run_id)
            break
        except AppError:
            # The draft broke the rules every try: the founder's own click tries again.
            continue
        await outreach_founder_ready.keep(
            user_id,
            product_id,
            customer,
            outreach_founder_ready.ReadyMessage(fingerprint=sign, drafted=drafted, site=site),
        )
        written += 1
    return written
