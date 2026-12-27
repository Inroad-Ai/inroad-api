"""Which connected enrichment connector actually gets used - the waterfall
design is in inroad-docs docs/architecture/services/api.md; this is the implementation."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import AppError
from app.schemas.dossier import EmailStatus, PeopleResult, Person
from app.services.connectors import apollo_enrichment, enrichment_budget, hunter, prospeo
from app.services.connectors import connections as connections_service
from app.services.connectors.contact_match import ContactMatch
from app.services.connectors.miss_cache import MissCache
from app.utils.http_client import get_client

logger = logging.getLogger(__name__)

# Apollo first: richer data when it's available (title, seniority, etc, not
# just email). Extend here when a third connector ships - nothing else
# needs to change, provider modules are looked up by name.
_PRIORITY = ("apollo", "hunter", "prospeo")

# People every connected provider answered "nothing" for. Keyed by the
# connected accounts too, so connecting another provider asks again.
_misses = MissCache()

_NO_PROVIDER_CONNECTED = AppError(
    "no_enrichment_provider_connected",
    "Connect an enrichment connector (Apollo, Hunter, Prospeo) on the Integrations page first.",
    status_code=400,
)


async def _lookup(
    provider: str, credential: str, name: str, organization_name: str | None, domain: str | None
) -> ContactMatch:
    client = get_client()
    if provider == "apollo":
        return await apollo_enrichment.match_person(
            name=name,
            organization_name=organization_name,
            domain=domain,
            access_token=credential,
            client=client,
        )
    if provider == "hunter":
        return await hunter.find_contact(
            name=name,
            organization_name=organization_name,
            domain=domain,
            api_key=credential,
            client=client,
        )
    if provider == "prospeo":
        return await prospeo.find_contact(
            name=name,
            organization_name=organization_name,
            domain=domain,
            api_key=credential,
            client=client,
        )
    raise ValueError(f"no lookup registered for provider {provider!r}")  # pragma: no cover


async def _safe_credential(get_credential, *, provider: str) -> str | None:
    """A revoked/expired OAuth token (Apollo) raises on refresh - that must
    never take down credential resolution for every *other* provider, or
    fail the caller outright. resolve_credentials degrading to 'skip this
    one provider' is the whole point of a waterfall."""
    try:
        return await get_credential
    except Exception as exc:  # noqa: BLE001 - deliberate catch-all, see docstring
        logger.warning("could not resolve %s credential: %s", provider, exc)
        return None


async def resolve_credentials(db: AsyncSession, *, user_id: UUID) -> dict[str, str]:
    """One call per request (routers/companies.py, services/people_records.py),
    so the actual waterfall below never needs db access - it's a plain dict
    from there on, same reasoning run_research already has for not taking a
    db session. Never raises: a broken connector is absent from the
    returned dict, not a failure of this call. Sequential, not gathered
    concurrently: both calls share this one AsyncSession, and SQLAlchemy's
    async session does not allow more than one operation on it at a time."""
    credentials: dict[str, str] = {}
    apollo_token = await _safe_credential(
        connections_service.get_valid_oauth_access_token(db, user_id=user_id, provider="apollo"),
        provider="apollo",
    )
    if apollo_token:
        credentials["apollo"] = apollo_token
    hunter_key = await _safe_credential(
        connections_service.get_decrypted_key(db, user_id=user_id, provider="hunter"),
        provider="hunter",
    )
    if hunter_key:
        credentials["hunter"] = hunter_key
    prospeo_key = await _safe_credential(
        connections_service.get_decrypted_key(db, user_id=user_id, provider="prospeo"),
        provider="prospeo",
    )
    if prospeo_key:
        credentials["prospeo"] = prospeo_key
    return credentials


def _miss_key(
    credentials: dict[str, str], name: str, organization_name: str | None, domain: str | None
) -> str:
    accounts = hashlib.sha256(
        "|".join(f"{provider}={credentials[provider]}" for provider in sorted(credentials)).encode()
    ).hexdigest()[:16]
    return f"{accounts}:{(domain or organization_name or '').lower()}:{name.strip().lower()}"


class ContactOptedOut(Exception):
    """A provider answered 451: the person asked it to stop using their data.
    Raised only to callers that ask for it (waterfall's raise_opt_out)."""

    def __init__(self, provider: str) -> None:
        super().__init__(f"{provider} reports the person opted out")
        self.provider = provider


_OPTED_OUT_STATUS = 451
# The user's own account has no lookups left.
_OUT_OF_CREDIT_STATUSES = frozenset({402, 429})


async def waterfall(
    credentials: dict[str, str],
    *,
    name: str,
    organization_name: str | None,
    domain: str | None,
    before_lookup: Callable[[], Awaitable[None]] | None = None,
    raise_opt_out: bool = False,
) -> tuple[ContactMatch | None, str | None]:
    """(None, None) means at least one connected provider was tried and none
    had anything new - not an error. Raises if every provider that was
    tried errored outright (and returns without raising if `credentials` is
    empty - the caller decides whether that's an error, see find_contact_info).
    Every attempted provider's failure reason is kept, not just the last
    one: Apollo failing on a scope issue and Hunter merely being
    unreachable are both worth telling the caller, since only one of those
    is actionable by them.

    `before_lookup` runs before each provider call (never for a remembered
    miss), so a caller can count the lookup or refuse it by raising.

    With `raise_opt_out`, a 451 from any provider raises ContactOptedOut at
    once, so the caller can drop the person; without it a 451 is one more
    refusal, as before."""
    miss_key = _miss_key(credentials, name, organization_name, domain)
    if await _misses.has(miss_key):
        return None, None

    clean_attempt = False
    failures: list[str] = []
    out_of_credit: str | None = None

    for provider in _PRIORITY:
        credential = credentials.get(provider)
        if credential is None:
            continue
        if before_lookup is not None:
            await before_lookup()
        try:
            match = await _lookup(provider, credential, name, organization_name, domain)
        except httpx.HTTPStatusError as exc:
            if raise_opt_out and exc.response.status_code == _OPTED_OUT_STATUS:
                raise ContactOptedOut(provider) from None
            logger.warning(
                "%s rejected the match request: %s %s",
                provider,
                exc.response.status_code,
                exc.response.text,
            )
            if exc.response.status_code in _OUT_OF_CREDIT_STATUSES:
                out_of_credit = out_of_credit or provider
            failures.append(
                f"{provider.capitalize()} rejected this request ({exc.response.status_code}) - "
                "usually a missing scope/permission, or the connected account's plan not "
                "including API access to this feature."
            )
            continue
        except httpx.HTTPError as exc:
            logger.warning("%s was unreachable: %s", provider, exc)
            failures.append(f"Could not reach {provider.capitalize()}.")
            continue

        clean_attempt = True
        if match.email or match.linkedin_url:
            return match, provider

    if not clean_attempt and out_of_credit:
        raise AppError(
            "provider_out_of_credit",
            f"Your {out_of_credit.capitalize()} account has no searches left.",
            status_code=409,
        )
    if not clean_attempt and failures:
        raise AppError("enrichment_failed", " ".join(failures), status_code=502)
    if clean_attempt and not failures:
        await _misses.add(miss_key)
    return None, None


async def find_contact_info(
    db: AsyncSession, *, user_id: UUID, name: str, organization_name: str | None, domain: str | None
) -> tuple[ContactMatch | None, str | None]:
    """The on-demand path's entry point - resolves credentials from db
    itself, then runs the same waterfall the batch pipeline uses, counting
    each provider call against the user's monthly cap."""
    credentials = await resolve_credentials(db, user_id=user_id)
    if not credentials:
        raise _NO_PROVIDER_CONNECTED

    async def spend() -> None:
        await enrichment_budget.spend_lookup(db, user_id=user_id)

    return await waterfall(
        credentials,
        name=name,
        organization_name=organization_name,
        domain=domain,
        before_lookup=spend,
    )


async def enrich_missing_contacts(
    people_result: PeopleResult,
    domain: str,
    company_name_hint: str | None,
    credentials: dict[str, str],
) -> PeopleResult:
    """The batch pass: only fills email, same scope this has always had -
    the LinkedIn-search tier already captures linkedin_url when a source
    publishes it, so email is the actual gap here. Filling linkedin_url too
    is the on-demand button's job (find_contact_info), not this pass's."""
    missing = [person for person in people_result.people if not person.email]
    if not missing or not credentials:
        return people_result
    if len(missing) > settings.contact_enrichment_batch_max:
        logger.info(
            "enriching %d of %d people without an email for %s",
            settings.contact_enrichment_batch_max,
            len(missing),
            domain,
        )
        missing = missing[: settings.contact_enrichment_batch_max]
    if not missing:
        return people_result

    async def _match_one(person: Person) -> tuple[ContactMatch | None, str | None]:
        return await waterfall(
            credentials, name=person.name, organization_name=company_name_hint, domain=domain
        )

    outcomes = await asyncio.gather(*(_match_one(p) for p in missing), return_exceptions=True)

    if all(isinstance(outcome, Exception) for outcome in outcomes):
        # Every lookup failed the same way - most likely a permissions/plan
        # issue on every connected provider, not a run of individual
        # misses. Surface it rather than quietly returning zero matches.
        raise outcomes[0]  # type: ignore[misc]

    # Keyed by object identity, not name: two people at the same company can
    # share a name (two "Sarah Chen"s in different departments), and `missing`
    # holds the same object references as people_result.people, so id()
    # correctly distinguishes them where a name string can't. Keying by name
    # let one person's match silently overwrite another's, or even a
    # different person's *existing* email, since the final pass below
    # checked every person in the full list, not just those in `missing`.
    found: dict[int, tuple[ContactMatch, str]] = {}  # id(person) -> (match, provider)
    for person, outcome in zip(missing, outcomes, strict=True):
        if isinstance(outcome, Exception):
            logger.warning("enrichment failed for %r: %s", person.name, outcome)
            continue
        match, provider = outcome
        if match and match.email:
            found[id(person)] = (match, provider)

    if not found:
        return people_result

    updated_people = [
        person.model_copy(
            update={
                "email": found[id(person)][0].email,
                "email_status": found[id(person)][0].email_status or EmailStatus.unknown,
                "email_confidence": found[id(person)][0].email_confidence,
                "email_provider": found[id(person)][1],
                "email_checked_at": datetime.now(UTC),
                "source": f"{person.source}+{found[id(person)][1]}",
            }
        )
        if id(person) in found
        else person
        for person in people_result.people
    ]
    return PeopleResult(people=updated_people)
