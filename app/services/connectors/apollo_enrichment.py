"""Apollo people-match calls, in two shapes: `match_person` is the raw
per-person lookup (used directly by the person profile page's on-demand
"Find with Apollo" action, via services/people_records.enrich_person), and
`enrich_missing_emails` is the batch pass the research pipeline runs over
everyone find_company_people's LinkedIn-search tier found but couldn't get
an email for (team-page tier already fills whatever's literally printed
next to a name; LinkedIn search never does - see people.py's module
docstring). Both need a connected Apollo account
(services/connectors/connections.get_valid_apollo_access_token).

An Apollo match is a third-party lookup, not something published next to
the person's name, so filling one in is a deliberate, tagged exception to
dossier.Person's "never guessed or constructed" rule - see its docstring
and the "+apollo" source suffix below.

Endpoint confirmed against docs.apollo.io/reference/people-enrichment, not
guessed: POST {apollo_base_url}/people/match, Bearer auth (OAuth tokens are
accepted directly, no separate API key), response at person.email /
person.linkedin_url.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import httpx

from app.core.config import settings
from app.schemas.dossier import PeopleResult, Person

logger = logging.getLogger(__name__)


@dataclass
class ApolloMatch:
    email: str | None
    linkedin_url: str | None


async def match_person(
    *,
    name: str,
    organization_name: str | None,
    domain: str | None,
    access_token: str,
    client: httpx.AsyncClient,
) -> ApolloMatch:
    response = await client.post(
        f"{settings.apollo_base_url}/people/match",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"name": name, "organization_name": organization_name, "domain": domain},
    )
    response.raise_for_status()
    matched = response.json().get("person") or {}
    return ApolloMatch(email=matched.get("email"), linkedin_url=matched.get("linkedin_url"))


async def _match_email(
    person: Person,
    domain: str,
    company_name_hint: str | None,
    access_token: str,
    client: httpx.AsyncClient,
) -> str | None:
    match = await match_person(
        name=person.name,
        organization_name=company_name_hint,
        domain=domain,
        access_token=access_token,
        client=client,
    )
    return match.email


async def enrich_missing_emails(
    people_result: PeopleResult,
    domain: str,
    company_name_hint: str | None,
    access_token: str,
    client: httpx.AsyncClient,
) -> PeopleResult:
    missing = [person for person in people_result.people if not person.email]
    if not missing:
        return people_result

    outcomes = await asyncio.gather(
        *(
            _match_email(person, domain, company_name_hint, access_token, client)
            for person in missing
        ),
        return_exceptions=True,
    )

    if all(isinstance(outcome, Exception) for outcome in outcomes):
        # Every lookup failed the same way - most likely the connected
        # account's token doesn't have the scope for this endpoint, not a
        # run of individual misses. Surface it rather than quietly
        # returning zero matches every time.
        raise outcomes[0]  # type: ignore[misc]

    matched_emails: dict[str, str] = {}
    for person, outcome in zip(missing, outcomes, strict=True):
        if isinstance(outcome, Exception):
            logger.warning("apollo match failed for %r: %s", person.name, outcome)
        elif outcome:
            matched_emails[person.name] = outcome

    if not matched_emails:
        return people_result

    updated_people = [
        person.model_copy(
            update={"email": matched_emails[person.name], "source": f"{person.source}+apollo"}
        )
        if person.name in matched_emails
        else person
        for person in people_result.people
    ]
    return PeopleResult(people=updated_people)
