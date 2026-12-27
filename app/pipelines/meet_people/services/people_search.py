"""The people search's calls to inroad-sourcing: send the brief for a round,
wait for it, and turn the answer into candidates."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from app.core.settings import settings
from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.pipelines.meet_people.core.errors import PeopleSearchFailed, PeopleSearchUnavailable
from app.pipelines.meet_people.schemas.meet import Candidate, OpenToTalk
from app.pipelines.meet_people.schemas.sourcing import (
    SourcingFoundPerson,
    SourcingPeopleSearch,
    SourcingPeopleSearchRequest,
    SourcingPlan,
    web_url,
)
from app.pipelines.meet_people.services import gates
from app.pipelines.meet_people.services.common_ground import MAX_QUOTE
from app.pipelines.meet_people.services.search_client import PeopleSearchClient
from app.services.sourcing_client import (
    SourcingAuthError,
    SourcingDisabled,
    SourcingError,
    SourcingNotConfigured,
    SourcingProtocolError,
    SourcingUnavailable,
    SourcingWaitTimeout,
)
from app.utils.email_domain import FREE_MAIL_DOMAINS, email_matches_domain

logger = logging.getLogger(__name__)

MAX_SKIP_NAMES = 100
LAST_ROUND = 2
# The user watches people arrive, so sourcing is asked more often than for other work.
POLL_SECONDS = 1.0

# Sourcing could not be reached or did not answer in time.
_UNREACHABLE = (
    SourcingNotConfigured,
    SourcingUnavailable,
    SourcingWaitTimeout,
    SourcingProtocolError,
    SourcingAuthError,
    SourcingDisabled,
)


def open_client() -> PeopleSearchClient:
    try:
        return PeopleSearchClient.from_settings()
    except SourcingNotConfigured:
        raise PeopleSearchUnavailable() from None


def own_domain(email: str | None) -> str | None:
    """The user's own work domain, so colleagues are not suggested."""
    domain = (email or "").rpartition("@")[2].strip().lower()
    return domain if domain and domain not in FREE_MAIL_DOMAINS else None


def request(
    intent: MeetPeopleIntent,
    *,
    run_id: UUID,
    round_: int,
    plan: SourcingPlan | None,
    skip_names: list[str],
    skip_domains: list[str],
) -> SourcingPeopleSearchRequest:
    """`run_id:round` is sourcing's idempotency key: a retried job finds the
    same search instead of paying for a second one. No user id, no name."""
    return SourcingPeopleSearchRequest(
        request_id=f"{run_id}:{round_}",
        who=intent.who,
        why=intent.why,
        where=intent.where,
        leave_out=intent.leave_out,
        skip_names=skip_names[:MAX_SKIP_NAMES],
        skip_domains=skip_domains,
        round=round_,
        plan=plan if round_ > 0 else None,
    )


async def submit(
    client: PeopleSearchClient, body: SourcingPeopleSearchRequest
) -> SourcingPeopleSearch:
    try:
        return await client.submit(body)
    except _UNREACHABLE:
        raise PeopleSearchUnavailable() from None


async def wait(
    client: PeopleSearchClient,
    search: SourcingPeopleSearch,
    on_read: Callable[[SourcingPeopleSearch], Awaitable[None]] | None = None,
) -> SourcingPeopleSearch:
    if not search.is_terminal:
        try:
            search = await client.wait(
                search.id,
                timeout=settings.sourcing_people_search_timeout_seconds,
                poll_interval=POLL_SECONDS,
                on_read=on_read,
            )
        except _UNREACHABLE:
            raise PeopleSearchUnavailable() from None
    if search.status.value == "failed":
        error = search.error
        raise PeopleSearchFailed(error.code if error else "unknown", error.message if error else "")
    return search


async def cancel(client: PeopleSearchClient, search_id: UUID) -> bool:
    """False when sourcing could not be told, such as an older version of it."""
    try:
        await client.cancel(search_id)
    except SourcingError as exc:
        logger.warning("people search not cancelled: %s", type(exc).__name__)
        return False
    return True


def _github_email_status(person: SourcingFoundPerson) -> str | None:
    """A GitHub profile's public email is matched to the person by name alone, so
    only one at their organization's own domain counts as published."""
    if not person.email:
        return None
    return "published" if email_matches_domain(person.email, person.org_domain) else "unverified"


def candidates(search: SourcingPeopleSearch) -> list[Candidate]:
    return as_candidates(search.people)


def as_candidates(people: list[SourcingFoundPerson]) -> list[Candidate]:
    """Only people with a source whose quote holds their name."""
    found = []
    for person in people:
        sources = [s for s in person.sources if gates.names_person(person.name, s.quote)]
        if not sources:
            continue
        found.append(
            Candidate(
                name=person.name,
                title=person.title,
                org=person.org,
                org_domain=person.org_domain,
                place=person.place,
                links=person.links,
                sources=sources,
                found_by=person.found_by,
                context=person.context,
                open_to_talk=OpenToTalk(
                    quote=person.open_to_talk.quote.strip()[:MAX_QUOTE],
                    source_url=person.open_to_talk.url,
                )
                if person.open_to_talk
                and person.open_to_talk.quote.strip()
                and web_url(person.open_to_talk.url)
                else None,
                email=person.email,
                email_status=_github_email_status(person),
                email_provider="github" if person.email else None,
            )
        )
    return found


def add_usage(total: dict[str, int], usage: dict[str, Any] | None) -> None:
    for key in ("olostep_credits", "olostep_searches", "olostep_reads", "llm_calls"):
        total[key] = total.get(key, 0) + int((usage or {}).get(key, 0))


def _wider(round_: int, plan: SourcingPlan) -> bool:
    """Whether sourcing would search anything new in this round. Round 1 moves
    to the second place; round 2 also searches by the role synonyms."""
    if round_ == 1:
        return len(plan.places) > 1
    return round_ == 2 and (len(plan.places) > 1 or bool(plan.role_synonyms))


def next_round(plan: SourcingPlan, after: int) -> int | None:
    """The first round after `after` that searches something new, or None."""
    return next((r for r in range(after + 1, LAST_ROUND + 1) if _wider(r, plan)), None)
