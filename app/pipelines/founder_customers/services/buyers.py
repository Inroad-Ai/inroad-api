"""Step 7, second half: a named buyer for the best customers. Sourcing's
people collector reads the company's own site and honours opt-outs, and the
customer search has already run it for every company it checked, choosing the
person to write to. This reads that person back; nothing here starts a people
run, searches the web for people or guesses an address."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.pipelines.founder_customers.schemas.founder import (
    CompanyPerson,
    Contact,
    ContactEmail,
    ContactPerson,
    Customer,
    FounderProfile,
    FounderResultBody,
)
from app.pipelines.founder_customers.services.buyer_match import (
    Buyer,
    buyer_by_id,
    ranked_buyers,
)
from app.pipelines.founder_customers.services.page_facts import links_from
from app.schemas.sourcing import SourcingPeopleList
from app.services.sourcing_client import (
    SourcingClient,
    SourcingConflict,
    SourcingDisabled,
)
from app.utils.domain import is_valid_domain, normalize_domain

logger = logging.getLogger(__name__)

TURNED_OFF_NOTE = (
    "Nobody was looked up by name, because reading people from websites is turned off."
)
SOME_FAILED_NOTE = "{count} of the best customers could not be checked for a person to write to."


@dataclass(frozen=True)
class BuyerPolicy:
    # Customers whose people are read, best ranked first. Sourcing already
    # collected them during the search: this only reads them back, and sourcing
    # allows 30 reads a minute.
    max_customers: int = 25
    at_once: int = 2
    total_seconds: float = 150.0


DEFAULT_BUYER_POLICY = BuyerPolicy()

# Pages on these belong to someone else: their people are not the customer's.
_SHARED_HOSTS = frozenset(
    {
        "github.com", "gitlab.com", "facebook.com", "instagram.com", "linkedin.com", "x.com",
        "twitter.com", "youtube.com", "google.com", "wikipedia.org", "linktr.ee", "medium.com",
    }
)  # fmt: skip
# People shown for one company; the first is the one to write to.
MAX_PEOPLE = 5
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


def to_person(buyer: Buyer) -> CompanyPerson:
    links = links_from(list(buyer.pages))
    github = next((link.url for link in links if link.kind == "github"), None)
    return CompanyPerson(
        name=buyer.name,
        title=buyer.title,
        source_url=buyer.source_url,
        own_site=True,
        links=links,
        # GitHub serves every account's public picture at this address.
        photo_url=f"{github}.png" if github else None,
        email=buyer.email,
    )


def with_buyer(contact: Contact, buyer: Buyer | None, inbox: str | None) -> Contact:
    """The best route there is: the person's own address, their profile, then
    the company's inbox, then what the search already found."""
    changes: dict[str, object] = {}
    if buyer is not None:
        changes["person"] = ContactPerson(**to_person(buyer).model_dump(exclude={"email"}))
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


def _own_names(customer: Customer) -> list[str]:
    return [customer.name, (own_domain(customer) or "").split(".", 1)[0]]


def _chosen(customer: Customer, listing: SourcingPeopleList) -> Buyer | None:
    """The person sourcing chose for this customer, when they are still on the
    list; the rules choose otherwise."""
    buyer_id = customer.contact.buyer_id
    if buyer_id is None:
        return None
    return buyer_by_id(listing.people, buyer_id, _own_names(customer))


async def add_buyers(
    client: SourcingClient,
    result: FounderResultBody,
    profile: FounderProfile,
    *,
    policy: BuyerPolicy = DEFAULT_BUYER_POLICY,
) -> FounderResultBody:
    """A contact is a bonus: whatever fails here, the customers stay."""
    titles = {t.id: t.buyer_titles for t in profile.customer_types}
    wanted = [
        (position, domain)
        for position, customer in enumerate(result.customers)
        if customer.contact.people_found and (domain := own_domain(customer)) is not None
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
                found[position] = await client.list_people(domain)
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
        ranked = ranked_buyers(
            listing.people, titles.get(customer.customer_type, []), _own_names(customer)
        )
        buyer = _chosen(customer, listing) or next(iter(ranked), None)
        contact = with_buyer(customer.contact, buyer, _shared_inbox(listing))
        others = [each for each in ranked if buyer is None or each.name != buyer.name]
        people = [to_person(each) for each in ([buyer] if buyer else []) + others]
        customers[position] = customer.model_copy(
            update={"contact": contact, "people": people[:MAX_PEOPLE]}
        )
    notes = list(result.notes)
    if turned_off.is_set():
        notes.append(TURNED_OFF_NOTE)
    elif missed := len(wanted) - len(found):
        notes.append(SOME_FAILED_NOTE.format(count=missed))
    return result.model_copy(update={"customers": customers, "notes": notes})
