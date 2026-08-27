"""Hunter.io Email Finder - a free-tier-friendly alternative to Apollo.
Apollo gates raw programmatic API access above its paid plans; Hunter's
free plan includes 50 API credits/month with no card required. API-key
auth only, no OAuth (see schemas/connection.py's ConnectionProvider).

Endpoints confirmed against hunter.io/api-documentation, not guessed:
GET https://api.hunter.io/v2/email-finder (api_key query param, response at
data.email / data.linkedin_url, 200 with a null email on no match, no
credit charged for a miss), GET /v2/account to validate a key before it's
saved.
"""

from __future__ import annotations

import httpx

from app.services.connectors.contact_match import ContactMatch

_BASE_URL = "https://api.hunter.io/v2"


async def validate_key(api_key: str, client: httpx.AsyncClient) -> bool:
    response = await client.get(f"{_BASE_URL}/account", params={"api_key": api_key})
    return response.status_code == 200


async def find_contact(
    *,
    name: str,
    organization_name: str | None,
    domain: str | None,
    api_key: str,
    client: httpx.AsyncClient,
) -> ContactMatch:
    # domain or company is required; prefer domain (Hunter matches it more
    # reliably than a free-text company name).
    params: dict[str, str] = {"api_key": api_key, "full_name": name}
    if domain:
        params["domain"] = domain
    elif organization_name:
        params["company"] = organization_name

    response = await client.get(f"{_BASE_URL}/email-finder", params=params)
    response.raise_for_status()
    data = response.json().get("data") or {}
    return ContactMatch(email=data.get("email"), linkedin_url=data.get("linkedin_url"))
