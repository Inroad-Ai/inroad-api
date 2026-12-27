"""Work emails for the top people, through the user's own Apollo, Hunter or
Prospeo account (the shared enrichment waterfall). Without one, nobody is
asked. A person who opted out with a provider is dropped from the run."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from app.core.errors import AppError
from app.pipelines.meet_people.schemas.meet import Candidate
from app.schemas.dossier import EmailStatus
from app.services.connectors import enrichment
from app.utils.email_domain import email_matches_domain

logger = logging.getLogger(__name__)

NOT_CONNECTED_NOTE = "Connect Hunter or Apollo on the Integrations page to find work emails"
CAP_NOTE = "You have used this month's contact lookups, so some emails were not looked up."
MISSED_NOTE = "Some email addresses could not be looked up this time."
_HAS_EMAIL = frozenset({"published", "verified"})


@dataclass(frozen=True)
class EmailPolicy:
    top: int = 5
    lookup_seconds: float = 15.0
    total_seconds: float = 60.0
    at_once: int = 2


DEFAULT_EMAIL_POLICY = EmailPolicy()


def _enriched_status(email: str, status: EmailStatus | None, person: Candidate) -> str:
    """A provider's "verified" is about the mailbox, not about this person: at
    another company's domain it is only as good as an unchecked address."""
    if status is None:
        return "unknown"
    if (
        status in (EmailStatus.verified, EmailStatus.published)
        and person.org_domain
        and not email_matches_domain(email, person.org_domain)
    ):
        return EmailStatus.unverified.value
    return status.value


def needs_email(person: Candidate) -> bool:
    has_one = person.email is not None and person.email_status in _HAS_EMAIL
    return not has_one and bool(person.org_domain or person.org)


async def add_emails(
    people: list[Candidate],
    *,
    credentials: dict[str, str],
    before_lookup: Callable[[], Awaitable[None]],
    removed: Counter[str],
    notes: list[str],
    policy: EmailPolicy = DEFAULT_EMAIL_POLICY,
) -> list[Candidate]:
    """The people, with emails where found and opted-out people left out. An
    email is a bonus: whatever fails here, the people stay."""
    wanted = [p for p in people[: policy.top] if needs_email(p)]
    if not wanted:
        return people
    if not credentials:
        notes.append(NOT_CONNECTED_NOTE)
        return people

    # Counting a lookup writes through the run's one session: one at a time.
    spend_lock = asyncio.Lock()
    gate = asyncio.Semaphore(policy.at_once)
    capped = asyncio.Event()
    opted_out: set[int] = set()
    missed = False
    stop_at = time.monotonic() + policy.total_seconds

    async def counted() -> None:
        async with spend_lock:
            await before_lookup()

    async def look_up(person: Candidate) -> None:
        nonlocal missed
        async with gate:
            if capped.is_set() or time.monotonic() >= stop_at:
                missed = True
                return
            try:
                async with asyncio.timeout(policy.lookup_seconds):
                    match, provider = await enrichment.waterfall(
                        credentials,
                        name=person.name,
                        organization_name=person.org,
                        domain=person.org_domain,
                        before_lookup=counted,
                        raise_opt_out=True,
                    )
            except enrichment.ContactOptedOut:
                opted_out.add(id(person))
                return
            except AppError as exc:
                if exc.code == "enrichment_cap_reached":
                    capped.set()
                missed = True
                return
            except Exception as exc:  # noqa: BLE001 - one lookup never fails the run
                logger.warning("meet people email lookup failed: %s", type(exc).__name__)
                missed = True
                return
            if match is None or not match.email:
                # Looked and found nothing: the app can say so instead of offering to look.
                person.email_checked_at = datetime.now(UTC)
            else:
                person.email = match.email
                person.email_status = _enriched_status(match.email, match.email_status, person)
                person.email_provider = provider
                person.email_checked_at = datetime.now(UTC)

    await asyncio.gather(*(look_up(p) for p in wanted))
    if capped.is_set():
        notes.append(CAP_NOTE)
    elif missed:
        notes.append(MISSED_NOTE)
    if opted_out:
        removed["opted_out"] += len(opted_out)
    return [p for p in people if id(p) not in opted_out]
