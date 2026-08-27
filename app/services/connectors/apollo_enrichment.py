"""Apollo's people-match call. services/connectors/enrichment.py is what
actually decides when this runs relative to other connectors (Hunter,
later ones) - this module only knows how to talk to Apollo.

An Apollo match is a third-party lookup, not something published next to
the person's name, so filling one in is a deliberate, tagged exception to
dossier.Person's "never guessed or constructed" rule - see its docstring
and enrichment.py's "+<provider>" source suffix.

Endpoint confirmed against docs.apollo.io/reference/people-enrichment, not
guessed: POST {apollo_base_url}/people/match, Bearer auth (OAuth tokens are
accepted directly, no separate API key), response at person.email /
person.linkedin_url.
"""

from __future__ import annotations

import httpx

from app.core.config import settings
from app.services.connectors.contact_match import ContactMatch


async def match_person(
    *,
    name: str,
    organization_name: str | None,
    domain: str | None,
    access_token: str,
    client: httpx.AsyncClient,
) -> ContactMatch:
    response = await client.post(
        f"{settings.apollo_base_url}/people/match",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"name": name, "organization_name": organization_name, "domain": domain},
    )
    response.raise_for_status()
    matched = response.json().get("person") or {}
    return ContactMatch(email=matched.get("email"), linkedin_url=matched.get("linkedin_url"))
