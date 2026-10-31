"""Hunter.io Email Finder - a free-tier-friendly alternative to Apollo.
Apollo gates raw programmatic API access above its paid plans; Hunter's
free plan includes 50 API credits/month with no card required. API-key
auth only, no OAuth (see schemas/connection.py's ConnectionProvider).

Endpoints confirmed against hunter.io/api-documentation, not guessed
(domain-search checked 2026-10-31: department and seniority filters,
personal type, each email with first_name/last_name/position/linkedin):
GET https://api.hunter.io/v2/email-finder (api_key query param, response at
data.email / data.linkedin_url, 200 with a null email on no match, no
credit charged for a miss), GET /v2/account to validate a key before it's
saved.
"""

from __future__ import annotations

import httpx

from app.services.connectors.contact_match import ContactMatch, FoundContact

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


async def domain_search(
    *,
    domain: str,
    departments: tuple[str, ...],
    api_key: str,
    client: httpx.AsyncClient,
    limit: int = 10,
) -> list[FoundContact]:
    """Named people at the domain in these Hunter departments (hr, it,
    executive...). Personal addresses only: a jobs@ inbox names nobody."""
    params = {
        "api_key": api_key,
        "domain": domain,
        "type": "personal",
        "department": ",".join(departments),
        "limit": str(limit),
    }
    response = await client.get(f"{_BASE_URL}/domain-search", params=params)
    response.raise_for_status()
    emails = (response.json().get("data") or {}).get("emails") or []
    found = []
    for entry in emails:
        name = " ".join(filter(None, (entry.get("first_name"), entry.get("last_name"))))
        if name and entry.get("value"):
            found.append(
                FoundContact(
                    name=name,
                    title=entry.get("position"),
                    email=entry["value"],
                    linkedin_url=entry.get("linkedin"),
                )
            )
    return found
