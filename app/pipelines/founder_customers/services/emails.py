"""Step 8: the email address of each named buyer, through the founder's own
Apollo or Hunter account. Without one, the step asks nobody."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.core.errors import AppError
from app.pipelines.founder_customers.schemas.founder import (
    Contact,
    ContactEmail,
    ContactPerson,
    Customer,
    FounderResultBody,
)
from app.pipelines.founder_customers.services.buyers import own_domain
from app.pipelines.founder_customers.services.email_finder import (
    PROVIDERS,
    Answer,
    EmailFinder,
    PersonFacts,
)

logger = logging.getLogger(__name__)

NOT_CONNECTED_NOTE = (
    "Connect Hunter or Apollo on the Integrations page to look up email addresses"
    " for the people named here."
)
REFUSED_NOTE = (
    "{provider} refused the email lookups. Check the connection, your plan"
    " and your remaining credits."
)
CAP_NOTE = "You have used this month's contact lookups, so some emails were not looked up."
SOME_MISSED_NOTE = "Some email addresses could not be looked up this time."


@dataclass(frozen=True)
class EmailPolicy:
    # No new person is started after this; a lookup already running finishes.
    total_seconds: float = 60.0
    lookup_seconds: float = 15.0


DEFAULT_EMAIL_POLICY = EmailPolicy()


def needs_email(customer: Customer) -> bool:
    """A named person at a known website, without their own address yet."""
    contact = customer.contact
    has_own = contact.email is not None and not contact.email.shared_inbox
    return contact.person is not None and not has_own and own_domain(customer) is not None


def with_answer(customer: Customer, answer: Answer) -> Contact:
    contact = customer.contact
    if answer.opted_out:
        return _without_person(customer)
    inbox = contact.email
    if answer.email is None:
        if inbox is not None or not answer.complete:
            return contact
        return contact.model_copy(update={"email": ContactEmail(status="not_found")})
    if inbox is not None and not answer.email.verified:
        # An address the company publishes beats one that may bounce.
        return contact
    email = ContactEmail(
        value=answer.email.value,
        status="verified" if answer.email.verified else "risky",
        found_by=answer.email.provider,
    )
    return contact.model_copy(update={"route": "email", "email": email})


def _without_person(customer: Customer) -> Contact:
    """They asked not to be processed, so neither name nor profile is kept."""
    contact = customer.contact
    changes: dict[str, object] = {"person": None}
    if contact.route == "profile":
        changes |= {"route": "phone" if customer.phone else "none", "link": None}
    return contact.model_copy(update=changes)


def _filled(person: ContactPerson, facts: PersonFacts) -> dict[str, object]:
    """What the page did not say. A link the company published stays."""
    known = {link.kind for link in person.links}
    return {
        "headline": person.headline or facts.headline,
        "place": person.place or facts.place,
        "photo_url": facts.photo_url or person.photo_url,
        "links": [*person.links, *(link for link in facts.links if link.kind not in known)],
    }


def after_answer(customer: Customer, answer: Answer) -> Customer:
    asked = customer.contact.person
    contact, people = with_answer(customer, answer), customer.people
    if asked is None:
        return customer
    if answer.opted_out:
        people = [each for each in people if each.name != asked.name]
    elif answer.person is not None and contact.person is not None:
        contact = contact.model_copy(
            update={"person": contact.person.model_copy(update=_filled(asked, answer.person))}
        )
        people = [
            each
            if each.name != asked.name
            else each.model_copy(update=_filled(each, answer.person))
            for each in people
        ]
    return customer.model_copy(update={"contact": contact, "people": people})


async def add_emails(
    result: FounderResultBody,
    *,
    credentials: dict[str, str],
    before_lookup: Callable[[], Awaitable[None]],
    on_found: Callable[[FounderResultBody], Awaitable[None]] | None = None,
    policy: EmailPolicy = DEFAULT_EMAIL_POLICY,
) -> FounderResultBody:
    """An email is a bonus: whatever fails here, the customers stay. One person
    at a time, because counting a lookup uses the run's one database session.
    `on_found` gets the list each time an address is found."""
    wanted = [i for i, customer in enumerate(result.customers) if needs_email(customer)]
    if not wanted:
        return result
    if not any(provider in credentials for provider in PROVIDERS):
        return result.model_copy(update={"notes": [*result.notes, NOT_CONNECTED_NOTE]})

    finder = EmailFinder(credentials, before_lookup, policy.lookup_seconds)
    customers, notes = list(result.customers), list(result.notes)
    stop_at = time.monotonic() + policy.total_seconds
    missed = False
    for position in wanted:
        customer = customers[position]
        person, domain = customer.contact.person, own_domain(customer)
        if person is None or domain is None:
            continue
        if time.monotonic() >= stop_at:
            missed = True
            break
        try:
            answer = await finder.find(name=person.name, company=customer.name, domain=domain)
        except AppError as exc:
            if exc.code != "enrichment_cap_reached":
                raise
            notes.append(CAP_NOTE)
            break
        missed = missed or not (answer.complete or answer.email)
        customers[position] = after_answer(customer, answer)
        if on_found is not None and answer.email is not None:
            await on_found(result.model_copy(update={"customers": list(customers)}))
    notes += [
        REFUSED_NOTE.format(provider=p.capitalize()) for p in PROVIDERS if p in finder.refused
    ]
    if missed and not finder.refused:
        notes.append(SOME_MISSED_NOTE)
    return result.model_copy(update={"customers": customers, "notes": notes})
