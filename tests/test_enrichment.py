"""The waterfall itself: which connector gets tried, in what order, and
what happens when one errors or comes up empty. Provider-specific call
shape is test_apollo_enrichment.py / test_hunter.py's job; this file
assumes match_person/find_contact work and only exercises dispatch,
ordering, and fallback."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.core.errors import AppError
from app.schemas.dossier import EmailStatus, PeopleResult, Person, PersonRole
from app.services.connectors import connections as connections_service
from app.services.connectors import enrichment
from app.services.connectors.contact_match import ContactMatch
from app.services.connectors.oauth import OAuthTokens
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio

EMPTY = ContactMatch(email=None, linkedin_url=None)
APOLLO_MATCH = ContactMatch(email="apollo@acme.com", linkedin_url=None)
HUNTER_MATCH = ContactMatch(email="hunter@acme.com", linkedin_url=None)


def _reject(status: int = 403) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://example.com")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError("rejected", request=request, response=response)


# --------------------------------------------------------------------------
# waterfall: ordering and fallback
# --------------------------------------------------------------------------


async def test_apollo_is_tried_first_and_hunter_is_never_called_on_a_match(monkeypatch):
    async def apollo_hit(**kwargs):
        return APOLLO_MATCH

    async def hunter_unreachable(**kwargs):
        raise AssertionError("hunter should not run once apollo matched")

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", apollo_hit)
    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_unreachable)

    match, provider = await enrichment.waterfall(
        {"apollo": "a-token", "hunter": "a-key"},
        name="Jane",
        organization_name="Acme",
        domain="acme.com",
    )

    assert match == APOLLO_MATCH
    assert provider == "apollo"


async def test_falls_through_to_hunter_when_apollo_has_no_match(monkeypatch):
    async def apollo_miss(**kwargs):
        return EMPTY

    async def hunter_hit(**kwargs):
        return HUNTER_MATCH

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", apollo_miss)
    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_hit)

    match, provider = await enrichment.waterfall(
        {"apollo": "a-token", "hunter": "a-key"},
        name="Jane",
        organization_name="Acme",
        domain="acme.com",
    )

    assert match == HUNTER_MATCH
    assert provider == "hunter"


async def test_falls_through_to_hunter_when_apollo_errors(monkeypatch):
    async def apollo_fails(**kwargs):
        raise _reject()

    async def hunter_hit(**kwargs):
        return HUNTER_MATCH

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", apollo_fails)
    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_hit)

    match, provider = await enrichment.waterfall(
        {"apollo": "a-token", "hunter": "a-key"},
        name="Jane",
        organization_name="Acme",
        domain="acme.com",
    )

    assert match == HUNTER_MATCH
    assert provider == "hunter"


async def test_a_provider_with_no_credential_is_skipped_entirely(monkeypatch):
    async def apollo_unreachable(**kwargs):
        raise AssertionError("apollo has no credential, it should not be called")

    async def hunter_hit(**kwargs):
        return HUNTER_MATCH

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", apollo_unreachable)
    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_hit)

    match, provider = await enrichment.waterfall(
        {"hunter": "a-key"}, name="Jane", organization_name="Acme", domain="acme.com"
    )

    assert match == HUNTER_MATCH
    assert provider == "hunter"


async def test_no_match_anywhere_returns_none_none_not_an_error(monkeypatch):
    async def miss(**kwargs):
        return EMPTY

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", miss)
    monkeypatch.setattr(enrichment.hunter, "find_contact", miss)

    match, provider = await enrichment.waterfall(
        {"apollo": "a-token", "hunter": "a-key"},
        name="Jane",
        organization_name="Acme",
        domain="acme.com",
    )

    assert match is None
    assert provider is None


async def test_no_credentials_at_all_returns_none_none_not_an_error():
    match, provider = await enrichment.waterfall(
        {}, name="Jane", organization_name="Acme", domain="acme.com"
    )

    assert (match, provider) == (None, None)


async def test_every_connected_provider_erroring_raises(monkeypatch):
    async def apollo_fails(**kwargs):
        raise _reject(403)

    async def hunter_fails(**kwargs):
        raise _reject(401)

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", apollo_fails)
    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_fails)

    with pytest.raises(AppError) as exc_info:
        await enrichment.waterfall(
            {"apollo": "a-token", "hunter": "a-key"},
            name="Jane",
            organization_name="Acme",
            domain="acme.com",
        )

    assert exc_info.value.code == "enrichment_failed"
    # Both failures are kept, not just the last one tried - Apollo's is the
    # more actionable of the two, and would be lost if only Hunter's survived.
    assert "Apollo" in exc_info.value.message
    assert "Hunter" in exc_info.value.message


# --------------------------------------------------------------------------
# resolve_credentials / find_contact_info
# --------------------------------------------------------------------------


async def test_resolve_credentials_returns_every_connected_provider(db_session, monkeypatch):
    user_id = await make_user(db_session, "both@enrich.test")

    async def always_valid(api_key, client):
        return True

    monkeypatch.setitem(connections_service._VALIDATORS, "hunter", always_valid)
    await connections_service.save_connection(
        db_session,
        user_id=user_id,
        provider="hunter",
        api_key="hunter-key",
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200))),
    )
    await connections_service.save_oauth_connection(
        db_session,
        user_id=user_id,
        provider="apollo",
        tokens=OAuthTokens(
            access_token="apollo-token",
            refresh_token="r",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        ),
    )

    credentials = await enrichment.resolve_credentials(db_session, user_id=user_id)

    assert credentials == {"apollo": "apollo-token", "hunter": "hunter-key"}


async def test_resolve_credentials_survives_one_providers_refresh_failing(db_session, monkeypatch):
    """A revoked/expired Apollo refresh token must not take Hunter's
    credential down with it, and must not raise at all - the whole point
    of resolve_credentials degrading gracefully per provider."""
    user_id = await make_user(db_session, "partial@enrich.test")

    async def always_valid(api_key, client):
        return True

    monkeypatch.setitem(connections_service._VALIDATORS, "hunter", always_valid)
    await connections_service.save_connection(
        db_session,
        user_id=user_id,
        provider="hunter",
        api_key="hunter-key",
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200))),
    )

    async def broken_apollo_token(db, *, user_id, provider):
        raise AppError("apollo_oauth_failed", "refresh token revoked", status_code=502)

    monkeypatch.setattr(connections_service, "get_valid_oauth_access_token", broken_apollo_token)

    credentials = await enrichment.resolve_credentials(db_session, user_id=user_id)

    assert credentials == {"hunter": "hunter-key"}


async def test_find_contact_info_raises_when_nothing_connected(db_session):
    user_id = await make_user(db_session, "none@enrich.test")

    with pytest.raises(AppError) as exc_info:
        await enrichment.find_contact_info(
            db_session, user_id=user_id, name="Jane", organization_name="Acme", domain="acme.com"
        )

    assert exc_info.value.code == "no_enrichment_provider_connected"


async def test_find_contact_info_delegates_to_the_waterfall(db_session, monkeypatch):
    user_id = await make_user(db_session, "resolved@enrich.test")

    async def fake_resolve(db, *, user_id):
        return {"hunter": "a-key"}

    async def fake_waterfall(credentials, **kwargs):
        assert credentials == {"hunter": "a-key"}
        return HUNTER_MATCH, "hunter"

    monkeypatch.setattr(enrichment, "resolve_credentials", fake_resolve)
    monkeypatch.setattr(enrichment, "waterfall", fake_waterfall)

    match, provider = await enrichment.find_contact_info(
        db_session, user_id=user_id, name="Jane", organization_name="Acme", domain="acme.com"
    )

    assert match == HUNTER_MATCH
    assert provider == "hunter"


# --------------------------------------------------------------------------
# enrich_missing_contacts: the batch pass run_research uses
# --------------------------------------------------------------------------

WITH_EMAIL = Person(
    name="Has Email", role_category=PersonRole.employee, source="team-page", email="has@acme.com"
)
MISSING = Person(name="Missing Email", role_category=PersonRole.founder, source="linkedin-search")


async def test_batch_pass_is_a_noop_with_no_credentials():
    result = await enrichment.enrich_missing_contacts(
        PeopleResult(people=[MISSING]), "acme.com", "Acme", {}
    )

    assert result.people == [MISSING]


async def test_batch_pass_fills_email_and_tags_the_provider_that_found_it(monkeypatch):
    async def apollo_miss(**kwargs):
        return EMPTY

    async def hunter_hit(**kwargs):
        return HUNTER_MATCH

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", apollo_miss)
    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_hit)

    result = await enrichment.enrich_missing_contacts(
        PeopleResult(people=[WITH_EMAIL, MISSING]),
        "acme.com",
        "Acme",
        {"apollo": "t", "hunter": "k"},
    )

    by_name = {person.name: person for person in result.people}
    assert by_name["Has Email"].email == "has@acme.com"  # untouched
    assert by_name["Missing Email"].email == "hunter@acme.com"
    assert by_name["Missing Email"].source == "linkedin-search+hunter"


async def test_batch_pass_every_person_failing_the_same_way_raises(monkeypatch):
    async def fails(**kwargs):
        raise _reject()

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", fails)
    monkeypatch.setattr(enrichment.hunter, "find_contact", fails)

    with pytest.raises(AppError):
        await enrichment.enrich_missing_contacts(
            PeopleResult(people=[MISSING]), "acme.com", "Acme", {"apollo": "t", "hunter": "k"}
        )


async def test_batch_pass_does_not_confuse_two_people_who_share_a_name(monkeypatch):
    """Regression test: `found` used to be keyed by name, so a second
    "Sarah Chen" missing an email could silently overwrite the email of a
    first "Sarah Chen" who already had one - even though she was never in
    `missing` and never looked up at all."""
    sarah_with_email = Person(
        name="Sarah Chen",
        role_category=PersonRole.employee,
        source="team-page",
        email="sarah.sales@acme.com",
    )
    sarah_missing_email = Person(
        name="Sarah Chen", role_category=PersonRole.founder, source="linkedin-search"
    )

    async def apollo_miss(**kwargs):
        return EMPTY

    async def hunter_hit(**kwargs):
        return HUNTER_MATCH  # hunter@acme.com

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", apollo_miss)
    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_hit)

    result = await enrichment.enrich_missing_contacts(
        PeopleResult(people=[sarah_with_email, sarah_missing_email]),
        "acme.com",
        "Acme",
        {"apollo": "t", "hunter": "k"},
    )

    with_email, missing_email = result.people
    assert with_email.email == "sarah.sales@acme.com"  # untouched, not overwritten
    assert missing_email.email == "hunter@acme.com"


# --------------------------------------------------------------------------
# credit guards: batch cap and remembered misses
# --------------------------------------------------------------------------


def _people_missing(count: int) -> PeopleResult:
    return PeopleResult(
        people=[
            Person(name=f"Person {n}", role_category=PersonRole.employee, source="team-page")
            for n in range(count)
        ]
    )


async def test_batch_pass_looks_up_at_most_the_configured_number_of_people(monkeypatch):
    lookups: list[str] = []

    async def hunter_hit(**kwargs):
        lookups.append(kwargs["name"])
        return HUNTER_MATCH

    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_hit)
    monkeypatch.setattr(enrichment.settings, "contact_enrichment_batch_max", 3)

    result = await enrichment.enrich_missing_contacts(
        _people_missing(10), "acme.com", "Acme", {"hunter": "k"}
    )

    assert lookups == ["Person 0", "Person 1", "Person 2"]
    assert sum(1 for person in result.people if person.email) == 3


async def test_a_batch_cap_of_zero_spends_nothing(monkeypatch):
    async def never(**kwargs):
        raise AssertionError("no lookup should run")

    monkeypatch.setattr(enrichment.hunter, "find_contact", never)
    monkeypatch.setattr(enrichment.settings, "contact_enrichment_batch_max", 0)

    people = _people_missing(2)
    result = await enrichment.enrich_missing_contacts(people, "acme.com", "Acme", {"hunter": "k"})

    assert result == people


async def test_a_person_nothing_had_is_not_looked_up_again(monkeypatch):
    calls = 0

    async def hunter_miss(**kwargs):
        nonlocal calls
        calls += 1
        return EMPTY

    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_miss)
    credentials = {"hunter": "k"}

    for _ in range(3):
        match, _provider = await enrichment.waterfall(
            credentials, name="Jane Doe", organization_name="Acme", domain="acme.com"
        )
        assert match is None

    assert calls == 1


async def test_connecting_another_provider_asks_again_about_a_remembered_miss(monkeypatch):
    async def miss(**kwargs):
        return EMPTY

    async def apollo_hit(**kwargs):
        return APOLLO_MATCH

    monkeypatch.setattr(enrichment.hunter, "find_contact", miss)
    await enrichment.waterfall(
        {"hunter": "k"}, name="Jane Doe", organization_name="Acme", domain="acme.com"
    )

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", apollo_hit)
    match, provider = await enrichment.waterfall(
        {"hunter": "k", "apollo": "t"},
        name="Jane Doe",
        organization_name="Acme",
        domain="acme.com",
    )

    assert (match, provider) == (APOLLO_MATCH, "apollo")


async def test_a_miss_is_not_remembered_when_a_provider_errored(monkeypatch):
    calls = 0

    async def apollo_down(**kwargs):
        raise _reject(500)

    async def hunter_miss(**kwargs):
        nonlocal calls
        calls += 1
        return EMPTY

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", apollo_down)
    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_miss)
    credentials = {"apollo": "t", "hunter": "k"}

    for _ in range(2):
        await enrichment.waterfall(
            credentials, name="Jane Doe", organization_name="Acme", domain="acme.com"
        )

    assert calls == 2


async def test_batch_pass_records_how_far_the_found_email_can_be_trusted(monkeypatch):
    async def apollo_miss(**kwargs):
        return EMPTY

    async def hunter_hit(**kwargs):
        return ContactMatch(
            email="found@acme.com",
            linkedin_url=None,
            email_status=EmailStatus.verified,
            email_confidence=93,
            provider="hunter",
        )

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", apollo_miss)
    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_hit)

    result = await enrichment.enrich_missing_contacts(
        PeopleResult(people=[MISSING]), "acme.com", "Acme", {"apollo": "t", "hunter": "k"}
    )

    [found] = result.people
    assert (found.email_status, found.email_confidence, found.email_provider) == (
        EmailStatus.verified,
        93,
        "hunter",
    )
    assert found.email_checked_at is not None


async def test_batch_pass_marks_an_email_without_a_provider_status_unknown(monkeypatch):
    async def hunter_hit(**kwargs):
        return HUNTER_MATCH

    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_hit)

    result = await enrichment.enrich_missing_contacts(
        PeopleResult(people=[MISSING]), "acme.com", "Acme", {"hunter": "k"}
    )

    assert result.people[0].email_status is EmailStatus.unknown


# --------------------------------------------------------------------------
# prospeo: third in the waterfall
# --------------------------------------------------------------------------

PROSPEO_MATCH = ContactMatch(email="prospeo@acme.com", linkedin_url=None, provider="prospeo")


async def test_prospeo_runs_third_after_apollo_and_hunter_miss(monkeypatch):
    calls: list[str] = []

    async def apollo_miss(**kwargs):
        calls.append("apollo")
        return EMPTY

    async def hunter_miss(**kwargs):
        calls.append("hunter")
        return EMPTY

    async def prospeo_hit(**kwargs):
        calls.append("prospeo")
        return PROSPEO_MATCH

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", apollo_miss)
    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_miss)
    monkeypatch.setattr(enrichment.prospeo, "find_contact", prospeo_hit)

    match, provider = await enrichment.waterfall(
        {"apollo": "a", "hunter": "h", "prospeo": "p"},
        name="Prospeo Order",
        organization_name="Acme",
        domain="acme.com",
    )

    assert calls == ["apollo", "hunter", "prospeo"]
    assert match == PROSPEO_MATCH
    assert provider == "prospeo"


async def test_prospeo_is_not_called_when_an_earlier_provider_matches(monkeypatch):
    async def hunter_hit(**kwargs):
        return HUNTER_MATCH

    async def prospeo_unreachable(**kwargs):
        raise AssertionError("prospeo should not run once hunter matched")

    monkeypatch.setattr(enrichment.hunter, "find_contact", hunter_hit)
    monkeypatch.setattr(enrichment.prospeo, "find_contact", prospeo_unreachable)

    _, provider = await enrichment.waterfall(
        {"hunter": "h", "prospeo": "p"},
        name="Prospeo Early",
        organization_name="Acme",
        domain="acme.com",
    )

    assert provider == "hunter"


async def test_every_provider_missing_returns_none_none(monkeypatch):
    async def miss(**kwargs):
        return EMPTY

    monkeypatch.setattr(enrichment.apollo_enrichment, "match_person", miss)
    monkeypatch.setattr(enrichment.hunter, "find_contact", miss)
    monkeypatch.setattr(enrichment.prospeo, "find_contact", miss)

    match, provider = await enrichment.waterfall(
        {"apollo": "a", "hunter": "h", "prospeo": "p"},
        name="Prospeo Nobody",
        organization_name="Acme",
        domain="acme.com",
    )

    assert (match, provider) == (None, None)


async def test_resolve_credentials_includes_the_prospeo_key(db_session, monkeypatch):
    user_id = await make_user(db_session, "prospeo@enrich.test")

    async def always_valid(api_key, client):
        return True

    monkeypatch.setitem(connections_service._VALIDATORS, "prospeo", always_valid)
    await connections_service.save_connection(
        db_session,
        user_id=user_id,
        provider="prospeo",
        api_key="prospeo-key",
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200))),
    )

    credentials = await enrichment.resolve_credentials(db_session, user_id=user_id)

    assert credentials == {"prospeo": "prospeo-key"}
