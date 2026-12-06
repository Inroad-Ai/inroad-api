"""Prospeo Enrich Person: a third email source after Apollo and Hunter.
API-key auth only (X-KEY header), like Hunter. With only_verified_email set,
Prospeo charges nothing for a miss.

POST https://api.prospeo.io/enrich-person answers 200 with the match at
person.email.email, or 400 with error_code NO_MATCH when it has nothing.
GET /account-information validates a key before it is saved.
"""

from __future__ import annotations

import httpx

from app.schemas.dossier import EmailStatus
from app.services.connectors.contact_match import ContactMatch

_BASE = "https://api.prospeo.io"


def _headers(api_key: str) -> dict[str, str]:
    return {"X-KEY": api_key, "Content-Type": "application/json"}


def _is_no_match(response: httpx.Response) -> bool:
    if response.status_code != 400:
        return False
    try:
        return response.json().get("error_code") == "NO_MATCH"
    except ValueError:
        return False


async def validate_key(api_key: str, client: httpx.AsyncClient) -> bool:
    response = await client.get(f"{_BASE}/account-information", headers=_headers(api_key))
    return response.status_code == 200


async def find_contact(
    *,
    name: str,
    organization_name: str | None,
    domain: str | None,
    api_key: str,
    client: httpx.AsyncClient,
) -> ContactMatch:
    data: dict[str, str] = {"full_name": name}
    if organization_name:
        data["company_name"] = organization_name
    if domain:
        data["company_website"] = domain

    response = await client.post(
        f"{_BASE}/enrich-person",
        headers=_headers(api_key),
        json={"only_verified_email": True, "data": data},
    )
    if _is_no_match(response):
        return ContactMatch(email=None, linkedin_url=None, provider="prospeo")
    response.raise_for_status()

    person = response.json().get("person") or {}
    email_block = person.get("email") or {}
    email = email_block.get("email")
    status = EmailStatus.verified if email_block.get("status") == "VERIFIED" else None
    return ContactMatch(
        email=email,
        linkedin_url=person.get("linkedin_url"),
        email_status=(status or EmailStatus.unverified) if email else None,
        email_confidence=None,
        provider="prospeo",
    )
