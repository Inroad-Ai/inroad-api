"""Step 7, second half: a named buyer for the best customers. Sourcing's
people collector reads the company's own site and honours opt-outs; nothing
here searches the web for people or guesses an address."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from uuid import UUID

from app.pipelines.founder_customers.schemas.founder import (
    Contact,
    ContactEmail,
    ContactPerson,
    Customer,
    FounderProfile,
    FounderResultBody,
)
from app.pipelines.founder_customers.services.buyer_match import Buyer, best_buyer
from app.schemas.sourcing import SourcingPeopleList, SourcingRunStatus
from app.services.sourcing_client import (
    SourcingClient,
    SourcingConflict,
    SourcingDisabled,
    SourcingError,
)
from app.services.sourcing_research import submit_people_when_free
from app.utils.domain import is_valid_domain, normalize_domain

logger = logging.getLogger(__name__)

TURNED_OFF_NOTE = (
    "Nobody was looked up by name, because reading people from websites is turned off."
)
SOME_FAILED_NOTE = "{count} of the best customers could not be checked for a person to write to."


@dataclass(frozen=True)
class BuyerPolicy:
    # Companies and places whose people are looked up, best ranked first. Each
    # may cost one of sourcing's hourly people runs.
    max_customers: int = 10
    # Sourcing runs two at once by default; more would only wait there.
    at_once: int = 2
    total_seconds: float = 150.0
    run_seconds: float = 60.0
    # A site read this recently is not read again.
    fresh_for: timedelta = timedelta(days=14)


DEFAULT_BUYER_POLICY = BuyerPolicy()

# Pages on these belong to someone else: their people are not the customer's.
_SHARED_HOSTS = frozenset(
    {
        "github.com", "gitlab.com", "facebook.com", "instagram.com", "linkedin.com", "x.com",
        "twitter.com", "youtube.com", "google.com", "wikipedia.org", "linktr.ee", "medium.com",
    }
)  # fmt: skip
# A general inbox the company reads, unlike careers@ or press@.
_OPEN_INBOXES = ("sales", "partnerships", "hello", "info", "contact", "office", "enquiries")


def own_domain(customer: Customer) -> str | None:
    if customer.kind not in ("company", "place") or not customer.url:
        return None
    domain = normalize_domain(urlsplit(customer.url).hostname or "")
    if not is_valid_domain(domain) or any(
        domain == host or domain.endswith("." + host) for host in _SHARED_HOSTS
    ):
        return None
    return domain


def _shared_inbox(listing: SourcingPeopleList) -> str | None:
    by_name = {
        channel.value.split("@", 1)[0].casefold(): channel.value
        for channel in listing.company_channels
        if channel.kind == "email"
    }
    return next((by_name[name] for name in _OPEN_INBOXES if name in by_name), None)


def with_buyer(contact: Contact, buyer: Buyer | None, inbox: str | None) -> Contact:
    """The best route there is: the person's own address, their profile, then
    the company's inbox, then what the search already found."""
    changes: dict[str, object] = {}
    if buyer is not None:
        changes["person"] = ContactPerson(
            name=buyer.name, title=buyer.title, source_url=buyer.source_url, own_site=True
        )
    if buyer is not None and buyer.email:
        changes["route"] = "email"
        changes["email"] = ContactEmail(value=buyer.email, status="not_checked", found_by="website")
    elif buyer is not None and buyer.profile:
        changes |= {"route": "profile", "link": buyer.profile}
    elif inbox:
        changes["route"] = "email"
        changes["email"] = ContactEmail(
            value=inbox, status="not_checked", shared_inbox=True, found_by="website"
        )
    return contact.model_copy(update=changes)


def _is_fresh(listing: SourcingPeopleList, policy: BuyerPolicy) -> bool:
    """Read recently, whoever was found: an empty team page stays empty."""
    since = datetime.now(UTC) - policy.fresh_for
    return any(
        c.last_attempt_outcome in ("succeeded", "no_sources")
        and c.last_attempt_at is not None
        and c.last_attempt_at >= since
        for c in listing.coverage
    )


async def _people(
    client: SourcingClient, domain: str, run_id: UUID, policy: BuyerPolicy
) -> SourcingPeopleList:
    listing = await client.list_people(domain)
    if _is_fresh(listing, policy):
        return listing
    run = await submit_people_when_free(
        client, domain, f"founder:{run_id}:{domain}"[:128], patience=policy.run_seconds
    )
    if not run.is_terminal:
        run = await client.wait_for_collection(
            client.get_people_run, run.id, timeout=policy.run_seconds
        )
    if run.status is SourcingRunStatus.failed:
        raise SourcingError(run.error.code if run.error else "unknown")
    return await client.list_people(domain)


async def add_buyers(
    client: SourcingClient,
    result: FounderResultBody,
    profile: FounderProfile,
    *,
    run_id: UUID,
    policy: BuyerPolicy = DEFAULT_BUYER_POLICY,
) -> FounderResultBody:
    """A contact is a bonus: whatever fails here, the customers stay."""
    titles = {t.id: t.buyer_titles for t in profile.customer_types}
    wanted = [
        (position, domain)
        for position, customer in enumerate(result.customers)
        if (domain := own_domain(customer)) is not None
    ][: policy.max_customers]
    if not wanted:
        return result
    gate = asyncio.Semaphore(policy.at_once)
    found: dict[int, SourcingPeopleList] = {}
    turned_off = asyncio.Event()

    async def look_up(position: int, domain: str) -> None:
        async with gate:
            if turned_off.is_set():
                return
            try:
                found[position] = await _people(client, domain, run_id, policy)
            except SourcingDisabled:
                turned_off.set()
            except SourcingConflict as exc:
                # The company asked not to be read: that is an answer.
                if "domain_suppressed" not in str(exc):
                    raise
                found[position] = SourcingPeopleList(domain=domain)

    tasks = [asyncio.create_task(look_up(*item)) for item in wanted]
    try:
        await asyncio.wait(tasks, timeout=policy.total_seconds)
    finally:
        for task in tasks:
            task.cancel()
    for outcome in await asyncio.gather(*tasks, return_exceptions=True):
        if isinstance(outcome, Exception):
            # The type only: a message may name the company.
            logger.warning("founder buyers: lookup failed: %s", type(outcome).__name__)
    customers = list(result.customers)
    for position, listing in found.items():
        customer = customers[position]
        buyer = best_buyer(listing.people, titles.get(customer.customer_type, []))
        contact = with_buyer(customer.contact, buyer, _shared_inbox(listing))
        customers[position] = customer.model_copy(update={"contact": contact})
    notes = list(result.notes)
    if turned_off.is_set():
        notes.append(TURNED_OFF_NOTE)
    elif missed := len(wanted) - len(found):
        notes.append(SOME_FAILED_NOTE.format(count=missed))
    return result.model_copy(update={"customers": customers, "notes": notes})
