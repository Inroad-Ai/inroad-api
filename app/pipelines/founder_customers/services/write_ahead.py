"""When a search is saved, the first message to its best few customers with an
address is written ahead, so the writer opens with a draft instead of a long wait.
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
from app.pipelines.founder_customers.services import writing_style
from app.pipelines.founder_customers.services.outreach_contacts import (
    customer_key,
    listing_competitors,
)
from app.services import outreach as outreach_service
from app.services import outreach_founder, outreach_founder_ready
from app.services import profile as profile_service

logger = logging.getLogger(__name__)

JOB = "write_ahead_job"
# One model call each, paid whether or not the founder writes to them, so at
# most TOP calls a search: a message that breaks the rules is not tried again
# here, and the founder's own click writes it with the usual tries.
TOP = 3
TRIES = 1


async def queue(run_id: UUID, user_id: UUID) -> None:
    """Best effort: without it the writer still drafts on open, only slower."""
    try:
        await get_arq_pool().enqueue_job(JOB, str(run_id), str(user_id), _job_id=f"{JOB}:{run_id}")
    except Exception:  # noqa: BLE001 - a missed write-ahead only costs time later
        logger.warning("write-ahead not queued for run %s", run_id, exc_info=True)


async def _started(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, product_id: UUID, customer: Customer
) -> bool:
    """The founder has started to write to them; their own click writes it."""
    contact = await contacts_db.get_by_key(
        db,
        user_id=user_id,
        goal_id=goal_id,
        product_id=product_id,
        customer_key=customer_key(customer),
    )
    return contact is not None


def can_be_sent(customer: Customer) -> bool:
    """A checked company with a named person and an address: without one a draft
    has nowhere to go."""
    email = customer.contact.email
    return customer.checked and customer.contact.person is not None and bool(email and email.value)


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
    rules = await writing_style.load(db, user_id=user_id, goal_id=goal_id)
    written = 0
    own = sorted((c for c in view.customers if view.run_id in c.found_in), key=lambda c: c.rank)
    for customer in [c for c in own if can_be_sent(c)][:TOP]:
        # Checked one at a time: the founder may click Write while the first is written.
        if await _started(
            db, user_id=user_id, goal_id=goal_id, product_id=product_id, customer=customer
        ):
            continue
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
        sign = outreach_founder_ready.fingerprint(facts, rules)
        if ready is not None and ready.fingerprint == sign:
            continue
        # A second job for the same search, or one still writing, has this customer.
        if not await outreach_founder_ready.claim(user_id, product_id, customer):
            continue
        try:
            drafted = await outreach_service.write_first_founder_message(
                provider, facts, tries=TRIES, rules=rules
            )
        except LLMError:
            logger.warning("write-ahead stopped for run %s: model refused", view.run_id)
            break
        except AppError:
            # The draft broke the rules: the founder's own click tries again.
            continue
        else:
            await outreach_founder_ready.keep(
                user_id,
                product_id,
                customer,
                outreach_founder_ready.ReadyMessage(fingerprint=sign, drafted=drafted, site=site),
            )
            written += 1
        finally:
            await outreach_founder_ready.release(user_id, product_id, customer)
    return written
