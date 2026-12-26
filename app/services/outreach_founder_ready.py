"""First messages written ahead for a founder's best customers, before the
founder opens the writer: kept in Redis per product and customer, so opening
it saves a draft at once instead of waiting for the model.

A ready message is only text. It is used once, only when the facts it was
written from are still the same, and only after the usual checks; it then
goes through the normal draft run and every send rule as before."""

from __future__ import annotations

import hashlib
import logging
from uuid import UUID

from pydantic import BaseModel, ValidationError

from app.core.arq_pool import get_arq_pool
from app.pipelines.founder_customers.schemas.founder import Customer
from app.pipelines.founder_customers.schemas.outreach import CustomerSite
from app.pipelines.founder_customers.services.outreach_contacts import customer_key
from app.schemas.outreach import DraftedOutreach
from app.services import outreach_founder

logger = logging.getLogger(__name__)

# Long enough for a founder to come back to a search the next day.
_TTL_SECONDS = 3 * 24 * 60 * 60


class ReadyMessage(BaseModel):
    fingerprint: str
    drafted: DraftedOutreach
    site: CustomerSite | None = None


def fingerprint(facts: outreach_founder.FounderFacts) -> str:
    return hashlib.sha256(outreach_founder.fact_text(facts).encode()).hexdigest()


def _key(user_id: UUID, product_id: UUID, customer: Customer) -> str:
    which = hashlib.sha1(customer_key(customer).encode()).hexdigest()[:16]
    return f"inroad:founder-ready:{user_id}:{product_id}:{which}"


async def keep(user_id: UUID, product_id: UUID, customer: Customer, message: ReadyMessage) -> None:
    await get_arq_pool().set(
        _key(user_id, product_id, customer), message.model_dump_json(), ex=_TTL_SECONDS
    )


async def find(user_id: UUID, product_id: UUID, customer: Customer) -> ReadyMessage | None:
    try:
        raw = await get_arq_pool().get(_key(user_id, product_id, customer))
    except Exception:  # noqa: BLE001 - a ready message only saves time; drafting goes on
        logger.warning("founder ready message not readable", exc_info=True)
        return None
    if not raw:
        return None
    try:
        return ReadyMessage.model_validate_json(raw)
    except ValidationError:
        return None


async def take(
    user_id: UUID, product_id: UUID, facts: outreach_founder.FounderFacts
) -> DraftedOutreach | None:
    """The ready message for these facts, once: a second ask writes a new one."""
    ready = await find(user_id, product_id, facts.customer)
    if ready is None or ready.fingerprint != fingerprint(facts):
        return None
    if outreach_founder.check(ready.drafted, facts) is not None:
        return None
    try:
        await get_arq_pool().delete(_key(user_id, product_id, facts.customer))
    except Exception:  # noqa: BLE001 - the draft is saved either way; the key expires
        logger.warning("founder ready message not cleared", exc_info=True)
    return ready.drafted
