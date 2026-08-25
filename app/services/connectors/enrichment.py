"""Decides which connected enrichment connector actually gets used, in both
places contact info gets looked up: the automatic pass every research run
makes over people the LinkedIn-search tier found but couldn't get an email
for (enrich_missing_contacts, called from services/research.py), and the
person profile page's on-demand "Find contact info" button
(find_contact_info, called from services/people_records.py).

Both go through the same waterfall: try each connected provider in
_PRIORITY order, stop at the first real match. A provider erroring doesn't
stop the waterfall - the next connected one still gets a chance - but if
every provider that was actually tried errors, that failure is what
surfaces, not a silent "nothing found". Provider modules
(apollo_enrichment.py, hunter.py) only know how to talk to their own API;
everything about ordering, fallback, and error shaping lives here so it
isn't duplicated per call site.
"""

from __future__ import annotations

import asyncio
import logging
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.schemas.dossier import PeopleResult, Person
from app.services.connectors import apollo_enrichment, hunter
from app.services.connectors import connections as connections_service
from app.services.connectors.contact_match import ContactMatch
from app.utils.http_client import get_client

logger = logging.getLogger(__name__)

# Apollo first: richer data when it's available (title, seniority, etc, not
# just email). Extend here when a third connector ships - nothing else
# needs to change, provider modules are looked up by name.
_PRIORITY = ("apollo", "hunter")

_NO_PROVIDER_CONNECTED = AppError(
    "no_enrichment_provider_connected",
    "Connect an enrichment connector (Apollo, Hunter) on the Integrations page first.",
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
    raise ValueError(f"no lookup registered for provider {provider!r}")  # pragma: no cover


async def resolve_credentials(db: AsyncSession, *, user_id: UUID) -> dict[str, str]:
    """One call per request (routers/companies.py, services/people_records.py),
    so the actual waterfall below never needs db access - it's a plain dict
    from there on, same reasoning run_research already has for not taking a
    db session."""
    credentials: dict[str, str] = {}
    apollo_token = await connections_service.get_valid_apollo_access_token(db, user_id=user_id)
    if apollo_token:
        credentials["apollo"] = apollo_token
    hunter_key = await connections_service.get_decrypted_key(db, user_id=user_id, provider="hunter")
    if hunter_key:
        credentials["hunter"] = hunter_key
    return credentials


async def waterfall(
    credentials: dict[str, str], *, name: str, organization_name: str | None, domain: str | None
) -> tuple[ContactMatch | None, str | None]:
    """(None, None) means at least one connected provider was tried and none
    had anything new - not an error. Raises if every provider that was
    tried errored outright (and returns without raising if `credentials` is
    empty - the caller decides whether that's an error, see find_contact_info)."""
    clean_attempt = False
    last_error: AppError | None = None

    for provider in _PRIORITY:
        credential = credentials.get(provider)
        if credential is None:
            continue
        try:
            match = await _lookup(provider, credential, name, organization_name, domain)
        except httpx.HTTPStatusError as exc:
            logger.warning(
                "%s rejected the match request: %s %s",
                provider,
                exc.response.status_code,
                exc.response.text,
            )
            last_error = AppError(
                "enrichment_rejected",
                f"{provider.capitalize()} rejected this request ({exc.response.status_code}). "
                "This usually means a missing scope/permission, or the connected account's "
                "plan doesn't include API access to this feature.",
                status_code=502,
            )
            continue
        except httpx.HTTPError as exc:
            logger.warning("%s was unreachable: %s", provider, exc)
            last_error = AppError(
                "enrichment_unreachable",
                f"Could not reach {provider.capitalize()}. Try again in a moment.",
                status_code=502,
            )
            continue

        clean_attempt = True
        if match.email or match.linkedin_url:
            return match, provider

    if not clean_attempt and last_error is not None:
        raise last_error
    return None, None


async def find_contact_info(
    db: AsyncSession, *, user_id: UUID, name: str, organization_name: str | None, domain: str | None
) -> tuple[ContactMatch | None, str | None]:
    """The on-demand path's entry point - resolves credentials from db
    itself, then runs the same waterfall the batch pipeline uses."""
    credentials = await resolve_credentials(db, user_id=user_id)
    if not credentials:
        raise _NO_PROVIDER_CONNECTED
    return await waterfall(
        credentials, name=name, organization_name=organization_name, domain=domain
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

    found: dict[str, tuple[str, str]] = {}  # name -> (email, provider)
    for person, outcome in zip(missing, outcomes, strict=True):
        if isinstance(outcome, Exception):
            logger.warning("enrichment failed for %r: %s", person.name, outcome)
            continue
        match, provider = outcome
        if match and match.email:
            found[person.name] = (match.email, provider)  # type: ignore[assignment]

    if not found:
        return people_result

    updated_people = [
        person.model_copy(
            update={
                "email": found[person.name][0],
                "source": f"{person.source}+{found[person.name][1]}",
            }
        )
        if person.name in found
        else person
        for person in people_result.people
    ]
    return PeopleResult(people=updated_people)
