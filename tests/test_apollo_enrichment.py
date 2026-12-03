"""Apollo's own people-match call in isolation, driven over
httpx.MockTransport. Ordering/fallback across connectors is
test_enrichment.py's job, not this module's."""

from __future__ import annotations

import httpx
import pytest

from app.services.connectors.apollo_enrichment import match_person

pytestmark = pytest.mark.asyncio


def _client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_a_match_returns_email_and_linkedin():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/people/match"
        assert request.headers["authorization"] == "Bearer token"
        return httpx.Response(
            200,
            json={
                "person": {"email": "found@acme.com", "linkedin_url": "https://linkedin.com/in/x"}
            },
        )

    match = await match_person(
        name="Jane Doe",
        organization_name="Acme",
        domain="acme.com",
        access_token="token",
        client=_client_for(handler),
    )

    assert match.email == "found@acme.com"
    assert match.linkedin_url == "https://linkedin.com/in/x"


async def test_no_match_returns_a_contact_match_with_nulls():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"person": {"email": None, "linkedin_url": None}})

    match = await match_person(
        name="Jane Doe",
        organization_name="Acme",
        domain="acme.com",
        access_token="token",
        client=_client_for(handler),
    )

    assert match.email is None
    assert match.linkedin_url is None


async def test_an_http_error_status_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error_code": "API_INACCESSIBLE"})

    with pytest.raises(httpx.HTTPStatusError):
        await match_person(
            name="Jane Doe",
            organization_name="Acme",
            domain="acme.com",
            access_token="token",
            client=_client_for(handler),
        )


async def _match(person: dict):
    return await match_person(
        name="Jane Doe",
        organization_name="Acme",
        domain="acme.com",
        access_token="token",
        client=_client_for(lambda request: httpx.Response(200, json={"person": person})),
    )


@pytest.mark.parametrize(
    ("apollo_status", "expected"),
    [("verified", "verified"), ("unverified", "unverified"), ("unavailable", "unverified")],
)
async def test_a_match_maps_apollos_email_status(apollo_status, expected):
    match = await _match({"email": "found@acme.com", "email_status": apollo_status})

    assert match.email_status.value == expected
    assert match.provider == "apollo"
    assert match.email_confidence is None


async def test_a_match_without_an_email_status_is_unknown():
    match = await _match({"email": "found@acme.com"})

    assert match.email_status.value == "unknown"


async def test_no_email_means_no_status():
    match = await _match({"email": None, "email_status": "verified"})

    assert match.email_status is None
