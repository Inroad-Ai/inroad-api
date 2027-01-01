"""A founder writes to a customer: the customer becomes a person row, which is
what the outreach feature (drafts, Gmail, send guard, replies) works on.

Nothing here calls a model or sends anything."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.pipelines.founder_customers.db import founder_contacts as contacts_db
from app.pipelines.founder_customers.models.founder_contact import FounderContact
from app.pipelines.founder_customers.schemas.founder import Competitor, Customer
from app.pipelines.founder_customers.schemas.outreach import (
    CustomerSite,
    FounderContactOut,
    ListingCompetitor,
)

FOUNDER_EMAIL_PROVIDER = "founder"
_CONTACT_NOT_FOUND = AppError(
    "founder_contact_not_found", "This customer has no message yet.", status_code=404
)


def host_of(url: str | None) -> str | None:
    if not url:
        return None
    raw = url.strip()
    if "://" not in raw:
        raw = f"https://{raw}"
    try:
        host = urlparse(raw).hostname
    except ValueError:
        return None
    if not host:
        return None
    return host.lower().removeprefix("www.")


def customer_key(customer: Customer) -> str:
    return key_of(customer.kind, customer.name, customer.url)


def key_of(kind: str, name: str, url: str | None) -> str:
    """The same customer in two searches gets the same key: the website's host
    and path, lower case, without "www." and the trailing slash. With no
    website: the kind and the name."""
    host = host_of(url)
    if host and url:
        raw = url.strip()
        if "://" not in raw:
            raw = f"https://{raw}"
        path = urlparse(raw).path.lower().rstrip("/")
        return f"{host}{path}"
    return f"{kind}:{name.strip().lower()}"


def listing_competitors(
    customer: Customer, competitors: list[Competitor]
) -> list[ListingCompetitor]:
    """Same rule as the web page: found through a competitor's customers, with
    a proof on that competitor's own host."""
    if "competitor_customers" not in customer.found_by:
        return []
    found: list[ListingCompetitor] = []
    for competitor in competitors:
        host = host_of(competitor.website)
        if host is None:
            continue
        for proof in customer.proof:
            if host_of(proof.url) == host:
                found.append(
                    ListingCompetitor(
                        name=competitor.name,
                        website=competitor.website,
                        about=competitor.about,
                        proof_url=proof.url,
                        quote=proof.quote,
                    )
                )
    return found


def email_status_for(customer: Customer) -> tuple[str | None, str | None]:
    """The address to keep and how far to trust it. A missing address is never
    saved."""
    email = customer.contact.email
    if email is None or not email.value or email.status == "not_found":
        return None, None
    if email.status == "verified":
        return email.value, "verified"
    if email.found_by == "website":
        return email.value, "published"
    if email.status == "risky":
        return email.value, "unverified"
    return email.value, "unknown"


def _dedup_key(product_id: UUID, key: str) -> str:
    return hashlib.sha1(f"{product_id}:{key}".encode()).hexdigest()[:16]


def _person_values(customer: Customer) -> dict[str, Any]:
    buyer = customer.contact.person
    address, status = email_status_for(customer)
    source = (buyer.source_url if buyer else None) or (
        customer.proof[0].url if customer.proof else customer.url
    )
    return {
        "name": buyer.name if buyer else customer.name,
        "title": buyer.title if buyer else None,
        "role_category": "other",
        "org_name": customer.name,
        "org_domain": host_of(customer.url),
        "why": customer.why,
        "source_url": source,
        "found_by": list(customer.found_by),
        "email": address,
        "email_status": status,
        "email_provider": customer.contact.email.found_by
        if address and customer.contact.email
        else None,
    }


async def save_customer(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    product_id: UUID,
    customer: Customer,
    competitors: list[Competitor],
) -> FounderContact:
    """Creates the person and the contact the first time, and refreshes the
    customer copy after that. A second call never makes a second person."""
    key = customer_key(customer)
    customer_json = customer.model_dump(mode="json")
    listed = [item.model_dump(mode="json") for item in listing_competitors(customer, competitors)]

    existing = await contacts_db.get_by_key(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, customer_key=key
    )
    if existing is None:
        try:
            async with db.begin_nested():
                values = _person_values(customer)
                person = Person(
                    user_id=user_id,
                    goal_id=goal_id,
                    company_id=None,
                    dedup_key=_dedup_key(product_id, key),
                    first_found_at=datetime.now(UTC),
                    last_seen_at=datetime.now(UTC),
                    **values,
                )
                db.add(person)
                await db.flush()
                existing = contacts_db.new_contact(
                    user_id=user_id,
                    goal_id=goal_id,
                    product_id=product_id,
                    person_id=person.id,
                    customer_key=key,
                    customer=customer_json,
                    competitors=listed,
                )
                db.add(existing)
                await db.flush()
        except IntegrityError:
            existing = await contacts_db.get_by_key(
                db, user_id=user_id, goal_id=goal_id, product_id=product_id, customer_key=key
            )
            if existing is None:
                raise
        else:
            await db.commit()
            return existing

    await _refresh(
        db, contact=existing, customer=customer, customer_json=customer_json, listed=listed
    )
    return existing


async def _refresh(
    db: AsyncSession,
    *,
    contact: FounderContact,
    customer: Customer,
    customer_json: dict[str, Any],
    listed: list[dict[str, Any]],
) -> None:
    contact.customer = customer_json
    contact.competitors = listed
    person = await db.get(Person, contact.person_id, with_for_update=True)
    if person is not None and not await contacts_db.has_sent(
        db, user_id=contact.user_id, person_id=person.id
    ):
        values = _person_values(customer)
        if person.email_provider == FOUNDER_EMAIL_PROVIDER:
            for field in ("email", "email_status", "email_provider"):
                values.pop(field)
        for field, value in values.items():
            setattr(person, field, value)
    await db.commit()


async def refresh_saved(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    product_id: UUID,
    customers: list[Customer],
    competitors: list[Competitor],
) -> int:
    """A founder can write to a customer while the search still runs, before
    its buyer and email are found. When the result is saved, those contacts
    take the full record, so the writer greets the buyer. Sent ones keep their
    person as it was. How many contacts were refreshed."""
    by_key = {customer_key(customer): customer for customer in customers}
    saved = await contacts_db.list_by_keys(
        db, user_id=user_id, goal_id=goal_id, product_id=product_id, customer_keys=list(by_key)
    )
    for contact in saved:
        customer = by_key[contact.customer_key]
        listed = [
            item.model_dump(mode="json") for item in listing_competitors(customer, competitors)
        ]
        await _refresh(
            db,
            contact=contact,
            customer=customer,
            customer_json=customer.model_dump(mode="json"),
            listed=listed,
        )
    return len(saved)


async def set_typed_email(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, email: str
) -> FounderContact:
    contact = await contacts_db.get_by_person(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    if contact is None:
        raise _CONTACT_NOT_FOUND
    await db.execute(
        update(Person)
        .where(Person.id == person_id, Person.user_id == user_id, Person.goal_id == goal_id)
        .values(
            email=email.strip().lower(),
            email_status="unverified",
            email_provider=FOUNDER_EMAIL_PROVIDER,
            email_confidence=None,
            email_checked_at=None,
        )
    )
    await db.commit()
    return contact


def _status(person: Person, drafts: list[OutreachDraft]) -> str:
    emails = [d for d in drafts if d.channel == "email"]
    if person.stage == "replied":
        return "replied"
    if person.stage == "contacted":
        return "contacted"
    if any(d.sent_at for d in emails):
        return "sent"
    if any(d.scheduled_for for d in emails):
        return "scheduled"
    if drafts:
        return "draft"
    return "none"


def to_out(
    contact: FounderContact, person: Person, product_name: str, drafts: list[OutreachDraft]
) -> FounderContactOut:
    customer = Customer.model_validate(contact.customer)
    emails = [d for d in drafts if d.channel == "email"]
    last = max(emails, key=lambda d: d.sequence_index) if emails else None
    threads = sorted((d for d in emails if d.gmail_thread_id), key=lambda d: d.sequence_index)
    return FounderContactOut(
        person_id=person.id,
        product_id=contact.product_id,
        product_name=product_name,
        customer_key=contact.customer_key,
        customer=customer,
        competitors=[ListingCompetitor.model_validate(c) for c in contact.competitors or []],
        site=CustomerSite.model_validate(contact.site) if contact.site else None,
        named_buyer=customer.contact.person is not None,
        name=person.name,
        title=person.title,
        email=person.email,
        email_status=person.email_status,
        status=_status(person, drafts),  # type: ignore[arg-type]
        subject=last.subject if last else None,
        body=last.body if last else None,
        sent_at=last.sent_at if last else None,
        scheduled_for=last.scheduled_for if last else None,
        contacted_at=person.contacted_at,
        gmail_thread_id=threads[0].gmail_thread_id if threads else None,
    )


async def contact_out(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, contact: FounderContact
) -> FounderContactOut:
    rows = await contacts_db.list_rows(
        db, user_id=user_id, goal_id=goal_id, person_id=contact.person_id
    )
    if not rows:
        raise _CONTACT_NOT_FOUND
    row, person, product_name = rows[0]
    drafts = (
        await contacts_db.drafts_by_person(
            db, user_id=user_id, goal_id=goal_id, person_ids=[person.id]
        )
    ).get(person.id, [])
    return to_out(row, person, product_name, drafts)


async def list_contacts(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID
) -> list[FounderContactOut]:
    rows = await contacts_db.list_rows(db, user_id=user_id, goal_id=goal_id)
    drafts = await contacts_db.drafts_by_person(
        db, user_id=user_id, goal_id=goal_id, person_ids=[person.id for _, person, _ in rows]
    )
    return [
        to_out(contact, person, name, drafts.get(person.id, [])) for contact, person, name in rows
    ]
