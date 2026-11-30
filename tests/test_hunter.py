"""Hunter's key validation and Email Finder call in isolation, driven over
httpx.MockTransport."""

from __future__ import annotations

import httpx
import pytest

from app.services.connectors.hunter import find_contact, validate_key

pytestmark = pytest.mark.asyncio


def _client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_validate_key_true_on_200():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/account"
        assert request.url.params["api_key"] == "a-key"
        return httpx.Response(200, json={"data": {"email": "me@acme.com"}})

    assert await validate_key("a-key", _client_for(handler)) is True


async def test_validate_key_false_on_401():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    assert await validate_key("bad-key", _client_for(handler)) is False


async def test_find_contact_prefers_domain_over_organization_name():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/email-finder"
        assert request.url.params["domain"] == "acme.com"
        assert "company" not in request.url.params
        assert request.url.params["full_name"] == "Jane Doe"
        return httpx.Response(
            200,
            json={
                "data": {"email": "jane@acme.com", "linkedin_url": "https://linkedin.com/in/jane"}
            },
        )

    match = await find_contact(
        name="Jane Doe",
        organization_name="Acme",
        domain="acme.com",
        api_key="a-key",
        client=_client_for(handler),
    )

    assert match.email == "jane@acme.com"
    assert match.linkedin_url == "https://linkedin.com/in/jane"


async def test_find_contact_falls_back_to_company_name_without_a_domain():
    def handler(request: httpx.Request) -> httpx.Response:
        assert "domain" not in request.url.params
        assert request.url.params["company"] == "Acme"
        return httpx.Response(200, json={"data": {"email": None, "linkedin_url": None}})

    match = await find_contact(
        name="Jane Doe",
        organization_name="Acme",
        domain=None,
        api_key="a-key",
        client=_client_for(handler),
    )

    assert match.email is None
    assert match.linkedin_url is None


async def test_an_http_error_status_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429)

    with pytest.raises(httpx.HTTPStatusError):
        await find_contact(
            name="Jane Doe",
            organization_name="Acme",
            domain="acme.com",
            api_key="a-key",
            client=_client_for(handler),
        )


def _finder_response(data: dict) -> httpx.AsyncClient:
    return _client_for(lambda request: httpx.Response(200, json={"data": data}))


async def _finder(data: dict):
    return await find_contact(
        name="Jane Doe",
        organization_name=None,
        domain="acme.com",
        api_key="a-key",
        client=_finder_response(data),
    )


@pytest.mark.parametrize(
    ("verification", "expected"),
    [
        ({"status": "valid"}, "verified"),
        ({"status": "accept_all"}, "accept_all"),
        ({"status": "unknown"}, "unverified"),
        ({"status": "invalid"}, "unverified"),
        ({"status": None}, "unverified"),
        (None, "unverified"),
    ],
)
async def test_find_contact_maps_hunters_verification_to_an_email_status(verification, expected):
    match = await _finder(
        {"email": "jane@acme.com", "confidence": 91, "verification": verification}
    )

    assert match.email_status.value == expected
    assert match.email_confidence == 91
    assert match.provider == "hunter"


async def test_find_contact_reads_the_score_when_there_is_no_confidence():
    match = await _finder({"email": "jane@acme.com", "score": 64})

    assert match.email_confidence == 64


async def test_find_contact_ignores_an_out_of_range_confidence():
    match = await _finder({"email": "jane@acme.com", "confidence": 250})

    assert match.email_confidence is None


async def test_find_contact_with_no_email_carries_no_status():
    match = await _finder({"email": None, "confidence": 90})

    assert (match.email_status, match.email_confidence) == (None, None)


async def test_domain_search_carries_each_addresss_trust():
    from app.services.connectors.hunter import domain_search

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "emails": [
                        {
                            "value": "sam@acme.com",
                            "first_name": "Sam",
                            "last_name": "Hire",
                            "confidence": 88,
                            "verification": {"status": "valid"},
                        },
                        {"value": "lee@acme.com", "first_name": "Lee", "last_name": "Lead"},
                    ]
                }
            },
        )

    found = await domain_search(
        domain="acme.com",
        departments=("hr",),
        api_key="a-key",
        client=_client_for(handler),
    )

    assert [(c.email_status.value, c.email_confidence, c.provider) for c in found] == [
        ("verified", 88, "hunter"),
        ("unverified", None, "hunter"),
    ]
