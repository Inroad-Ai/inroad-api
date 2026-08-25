"""Driven over httpx.MockTransport, same shape as test_people.py - no real
network, no real Apollo call."""

from __future__ import annotations

import httpx
import pytest

from app.schemas.dossier import PeopleResult, Person, PersonRole
from app.services.connectors.apollo_enrichment import enrich_missing_emails

pytestmark = pytest.mark.asyncio

WITH_EMAIL = Person(
    name="Has Email",
    role_category=PersonRole.employee,
    source="team-page",
    email="has-email@acme.com",
)
MISSING_EMAIL = Person(
    name="Missing Email", role_category=PersonRole.founder, source="linkedin-search"
)


def _client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_people_who_already_have_an_email_are_never_called():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"person": {"email": "should-not-be-used@acme.com"}})

    result = await enrich_missing_emails(
        PeopleResult(people=[WITH_EMAIL]), "acme.com", "Acme", "token", _client_for(handler)
    )

    assert calls == 0
    assert result.people[0].email == "has-email@acme.com"


async def test_a_matched_email_fills_the_gap_and_tags_the_source():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/people/match"
        assert request.headers["authorization"] == "Bearer token"
        return httpx.Response(200, json={"person": {"email": "found@acme.com"}})

    result = await enrich_missing_emails(
        PeopleResult(people=[MISSING_EMAIL]), "acme.com", "Acme", "token", _client_for(handler)
    )

    assert result.people[0].email == "found@acme.com"
    assert result.people[0].source == "linkedin-search+apollo"


async def test_no_match_leaves_the_person_untouched():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"person": {"email": None}})

    result = await enrich_missing_emails(
        PeopleResult(people=[MISSING_EMAIL]), "acme.com", "Acme", "token", _client_for(handler)
    )

    assert result.people[0].email is None
    assert result.people[0].source == "linkedin-search"


async def test_a_single_persons_failure_does_not_block_the_others():
    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        if "Fails" in body:
            return httpx.Response(500)
        return httpx.Response(200, json={"person": {"email": "found@acme.com"}})

    fails = Person(name="Fails", role_category=PersonRole.employee, source="linkedin-search")
    result = await enrich_missing_emails(
        PeopleResult(people=[MISSING_EMAIL, fails]),
        "acme.com",
        "Acme",
        "token",
        _client_for(handler),
    )

    by_name = {person.name: person for person in result.people}
    assert by_name["Missing Email"].email == "found@acme.com"
    assert by_name["Fails"].email is None


async def test_every_lookup_failing_the_same_way_raises_rather_than_silently_matching_nothing():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": "insufficient scope"})

    with pytest.raises(httpx.HTTPStatusError):
        await enrich_missing_emails(
            PeopleResult(people=[MISSING_EMAIL]), "acme.com", "Acme", "token", _client_for(handler)
        )
