"""One person's email address, asked of the founder's own Apollo and Hunter
accounts. The calls themselves are the shared connectors; what is ours is when
to stop asking and which answer to keep."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

import httpx

from app.pipelines.founder_customers.schemas.facts import SocialLink
from app.pipelines.founder_customers.services.page_facts import links_from
from app.schemas.dossier import EmailStatus
from app.services.connectors import apollo_enrichment, hunter
from app.services.connectors.contact_match import ContactMatch
from app.services.connectors.miss_cache import MissCache
from app.services.email_trust import trust_rank
from app.utils.domain import normalize_domain
from app.utils.http_client import get_client

logger = logging.getLogger(__name__)

Provider = Literal["apollo", "hunter"]


async def _ask_apollo(name: str, company: str, domain: str, credential: str) -> ContactMatch:
    return await apollo_enrichment.match_person(
        name=name,
        organization_name=company,
        domain=domain,
        access_token=credential,
        client=get_client(),
    )


async def _ask_hunter(name: str, company: str, domain: str, credential: str) -> ContactMatch:
    return await hunter.find_contact(
        name=name,
        organization_name=company,
        domain=domain,
        api_key=credential,
        client=get_client(),
    )


# In the order they are asked, as in services/connectors/enrichment.py. A new
# provider is one line here.
PROVIDERS: dict[Provider, Callable[[str, str, str, str], Awaitable[ContactMatch]]] = {
    "apollo": _ask_apollo,
    "hunter": _ask_hunter,
}

# The account cannot be used: bad key, no credits left, or a plan without
# this feature. Asking about the next person would get the same answer.
_ACCOUNT_REFUSED = frozenset({401, 402, 403, 422, 429})
# The provider has nothing for this person or this domain.
_NOTHING_FOUND = frozenset({400, 404})
# The person asked the provider to stop using their data.
_PERSON_OPTED_OUT = 451

# Apollo's stand-in when an address exists but the account may not see it.
_LOCKED_PREFIX = "email_not_unlocked"
_PRIVATE_MAILBOXES = frozenset(
    {
        "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com",
        "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com", "gmx.com",
    }
)  # fmt: skip


@dataclass(frozen=True)
class FoundEmail:
    value: str
    verified: bool
    provider: Provider


@dataclass(frozen=True)
class PersonFacts:
    headline: str | None = None
    place: str | None = None
    photo_url: str | None = None
    links: tuple[SocialLink, ...] = ()


@dataclass(frozen=True)
class Answer:
    """No email and not opted out: nobody knew the address. `complete` is
    False when a provider could not be asked, so "not found" is not certain."""

    email: FoundEmail | None = None
    opted_out: bool = False
    complete: bool = True
    # Only from a match at the company asked about, never a namesake's.
    person: PersonFacts | None = None


@dataclass
class EmailFinder:
    """Lives for one run, so an account that refuses is asked only once."""

    credentials: dict[str, str]
    # Counts a lookup against the user's monthly cap, or raises to refuse it.
    before_lookup: Callable[[], Awaitable[None]]
    lookup_seconds: float = 15.0
    refused: set[Provider] = field(default_factory=set)

    async def find(self, *, name: str, company: str, domain: str) -> Answer:
        best: tuple[int, FoundEmail] | None = None
        person: PersonFacts | None = None
        complete = True
        for provider, ask in PROVIDERS.items():
            credential = self.credentials.get(provider)
            if credential is None:
                continue
            if provider in self.refused:
                complete = False
                continue
            miss = _miss_key(provider, credential, name, domain)
            if await _misses.has(miss):
                continue
            await self.before_lookup()
            try:
                async with asyncio.timeout(self.lookup_seconds):
                    match = await ask(name, company, domain, credential)
            except httpx.HTTPStatusError as exc:
                # Never log the error itself: its URL holds the key and name.
                code = exc.response.status_code
                if code == _PERSON_OPTED_OUT:
                    return Answer(opted_out=True)
                if code not in _NOTHING_FOUND:
                    logger.warning("founder emails: %s answered %s", provider, code)
                    complete = False
                    if code in _ACCOUNT_REFUSED:
                        self.refused.add(provider)
                    continue
                match = None
            except (httpx.HTTPError, TimeoutError, ValueError) as exc:
                logger.warning("founder emails: %s failed: %s", provider, type(exc).__name__)
                complete = False
                continue
            person = person or _person_facts(match, domain)
            found = _usable(match, domain, provider)
            if found is None:
                await _misses.add(miss)
                continue
            if found.verified:
                return Answer(email=found, person=person)
            rank = trust_rank(match.email_status if match else None)
            if best is None or rank > best[0]:
                best = (rank, found)
        return Answer(email=best[1] if best else None, complete=complete, person=person)


_misses = MissCache()


def _miss_key(provider: Provider, credential: str, name: str, domain: str) -> str:
    account = hashlib.sha256(credential.encode()).hexdigest()[:16]
    return f"founder:{provider}:{account}:{domain}:{name.strip().casefold()}"


def _same_company(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain) or domain.endswith("." + host)


def _person_facts(match: ContactMatch | None, domain: str) -> PersonFacts | None:
    if match is None:
        return None
    mailbox = (match.email or "").rpartition("@")[2].casefold()
    employer = normalize_domain(match.employer_domain or "")
    if not any(host and _same_company(host, domain) for host in (employer, mailbox)):
        return None
    urls = match.profile_urls or ([match.linkedin_url] if match.linkedin_url else [])
    facts = PersonFacts(match.headline, match.place, match.photo_url, tuple(links_from(urls)))
    return facts if facts != PersonFacts() else None


def _usable(match: ContactMatch | None, domain: str, provider: Provider) -> FoundEmail | None:
    """A work address, or nothing. One at another company's domain may belong
    to a namesake or an old job, so it is never called verified."""
    value = (match.email or "").strip() if match else ""
    local, _, host = value.rpartition("@")
    host = host.casefold()
    if not local or not host:
        return None
    if local.casefold().startswith(_LOCKED_PREFIX) or host in _PRIVATE_MAILBOXES:
        return None
    return FoundEmail(
        value=value,
        verified=_same_company(host, domain) and match.email_status == EmailStatus.verified,
        provider=provider,
    )
