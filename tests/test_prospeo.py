"""Prospeo's key validation and Enrich Person call in isolation, driven over
httpx.MockTransport."""

from __future__ import annotations

import json

import httpx
import pytest

from app.schemas.dossier import EmailStatus
from app.services.connectors.prospeo import find_contact, validate_key

pytestmark = pytest.mark.asyncio


def _client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _find(handler, *, organization_name="Acme", domain="acme.com"):
    return await find_contact(
        name="Jane Doe",
        organization_name=organization_name,
        domain=domain,
        api_key="a-key",
        client=_client_for(handler),
    )


async def test_validate_key_true_on_200():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/account-information"
        assert request.headers["X-KEY"] == "a-key"
        return httpx.Response(200, json={"error": False})

    assert await validate_key("a-key", _client_for(handler)) is True


async def test_validate_key_false_on_401():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    assert await validate_key("bad-key", _client_for(handler)) is False


async def test_find_contact_verified():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/enrich-person"
        assert request.headers["X-KEY"] == "a-key"
        return httpx.Response(
            200,
            json={
                "error": False,
                "person": {
                    "linkedin_url": "https://linkedin.com/in/jane",
                    "email": {"email": "jane@acme.com", "status": "VERIFIED"},
                },
            },
        )

    match = await _find(handler)

    assert match.email == "jane@acme.com"
    assert match.linkedin_url == "https://linkedin.com/in/jane"
    assert match.email_status == EmailStatus.verified
    assert match.provider == "prospeo"


async def test_find_contact_non_verified_status_is_unverified():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"person": {"email": {"email": "jane@acme.com", "status": "CATCH_ALL"}}}
        )

    match = await _find(handler)

    assert match.email_status == EmailStatus.unverified


async def test_find_contact_no_match_is_an_empty_result_not_an_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": True, "error_code": "NO_MATCH"})

    match = await _find(handler)

    assert match.email is None
    assert match.linkedin_url is None
    assert match.email_status is None
    assert match.provider == "prospeo"


async def test_find_contact_other_errors_still_raise():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": True, "error_code": "INVALID_API_KEY"})

    with pytest.raises(httpx.HTTPStatusError):
        await _find(handler)


async def test_find_contact_sends_only_verified_with_domain_as_company_website():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(400, json={"error": True, "error_code": "NO_MATCH"})

    await _find(handler)

    assert seen == {
        "only_verified_email": True,
        "data": {
            "full_name": "Jane Doe",
            "company_name": "Acme",
            "company_website": "acme.com",
        },
    }


async def test_find_contact_omits_company_fields_it_does_not_have():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(400, json={"error": True, "error_code": "NO_MATCH"})

    await _find(handler, organization_name=None, domain=None)

    assert seen["data"] == {"full_name": "Jane Doe"}
