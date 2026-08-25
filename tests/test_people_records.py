"""Tests for the persisted people table: upsert idempotency on re-research,
stage transitions, and setting a company's primary contact - against the
real Postgres test database (see conftest.py's db_session fixture), each
test in its own rolled-back transaction.
"""

from __future__ import annotations

import uuid

import httpx
import pytest

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import people as people_db
from app.schemas.dossier import Person, PersonRole
from app.schemas.people import PersonStage
from app.services import people_records as people_records_service
from app.services.connectors.apollo_enrichment import ApolloMatch
from tests.helpers import make_user


async def _make_company(db_session, user_id, domain="acme.com", **overrides):
    from app.models.company import Company

    company = Company(user_id=user_id, domain=domain, **overrides)
    db_session.add(company)
    await db_session.flush()
    return company


JANE = Person(name="Jane Doe", role_category=PersonRole.founder, title="CEO", source="team-page")


# --------------------------------------------------------------------------
# upsert idempotency
# --------------------------------------------------------------------------


async def test_upsert_creates_one_row_per_person(db_session):
    owner = await make_user(db_session, "upsert@people.test")
    company = await _make_company(db_session, owner)

    rows = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )

    assert len(rows) == 1
    assert rows[0].name == "Jane Doe"
    assert rows[0].role_category == "founder"
    assert rows[0].stage == PersonStage.found.value


async def test_re_upserting_the_same_person_updates_the_row_not_duplicates_it(db_session):
    owner = await make_user(db_session, "reupsert@people.test")
    company = await _make_company(db_session, owner)

    await people_db.upsert_people(db_session, user_id=owner, company_id=company.id, people=[JANE])
    updated_jane = JANE.model_copy(update={"title": "Co-CEO"})
    await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[updated_jane]
    )

    rows = await people_db.list_people_for_company(db_session, user_id=owner, company_id=company.id)
    assert len(rows) == 1
    assert rows[0].title == "Co-CEO"


async def test_re_upserting_does_not_reset_stage_or_contacted_at(db_session):
    owner = await make_user(db_session, "preserve@people.test")
    company = await _make_company(db_session, owner)

    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )
    await people_records_service.update_person_stage(
        db_session, user_id=owner, person_id=person.id, new_stage=PersonStage.contacted
    )

    await people_db.upsert_people(db_session, user_id=owner, company_id=company.id, people=[JANE])

    reread = await people_db.get_person(db_session, user_id=owner, person_id=person.id)
    assert reread.stage == PersonStage.contacted.value
    assert reread.contacted_at is not None


async def test_upsert_is_case_insensitive_on_name(db_session):
    owner = await make_user(db_session, "case@people.test")
    company = await _make_company(db_session, owner)

    await people_db.upsert_people(db_session, user_id=owner, company_id=company.id, people=[JANE])
    lowercase_jane = JANE.model_copy(update={"name": "jane doe"})
    await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[lowercase_jane]
    )

    rows = await people_db.list_people_for_company(db_session, user_id=owner, company_id=company.id)
    assert len(rows) == 1


# --------------------------------------------------------------------------
# stage transitions
# --------------------------------------------------------------------------


async def test_first_move_to_contacted_sets_contacted_at(db_session):
    owner = await make_user(db_session, "stage@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )

    updated = await people_records_service.update_person_stage(
        db_session, user_id=owner, person_id=person.id, new_stage=PersonStage.contacted
    )

    assert updated.contacted_at is not None


async def test_re_entering_contacted_does_not_move_the_timestamp(db_session):
    owner = await make_user(db_session, "restage@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )

    first = await people_records_service.update_person_stage(
        db_session, user_id=owner, person_id=person.id, new_stage=PersonStage.contacted
    )
    await people_records_service.update_person_stage(
        db_session, user_id=owner, person_id=person.id, new_stage=PersonStage.replied
    )
    back_to_contacted = await people_records_service.update_person_stage(
        db_session, user_id=owner, person_id=person.id, new_stage=PersonStage.contacted
    )

    assert back_to_contacted.contacted_at == first.contacted_at


async def test_updating_an_unknown_person_404s(db_session):
    owner = await make_user(db_session, "unknown@people.test")

    with pytest.raises(AppError) as exc_info:
        await people_records_service.update_person_stage(
            db_session, user_id=owner, person_id=uuid.uuid4(), new_stage=PersonStage.contacted
        )

    assert exc_info.value.status_code == 404


async def test_updating_someone_elses_person_404s(db_session):
    owner = await make_user(db_session, "mine@people.test")
    other = await make_user(db_session, "notmine@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )

    with pytest.raises(AppError) as exc_info:
        await people_records_service.update_person_stage(
            db_session, user_id=other, person_id=person.id, new_stage=PersonStage.contacted
        )

    assert exc_info.value.status_code == 404


# --------------------------------------------------------------------------
# primary contact
# --------------------------------------------------------------------------


async def test_set_primary_contact_happy_path(db_session):
    owner = await make_user(db_session, "primary@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )

    updated = await people_records_service.set_primary_contact(
        db_session, user_id=owner, company_id=company.id, person_id=person.id
    )

    assert updated.primary_contact_id == person.id


async def test_set_primary_contact_to_none_clears_it(db_session):
    owner = await make_user(db_session, "clear@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )
    await people_records_service.set_primary_contact(
        db_session, user_id=owner, company_id=company.id, person_id=person.id
    )

    cleared = await people_records_service.set_primary_contact(
        db_session, user_id=owner, company_id=company.id, person_id=None
    )

    assert cleared.primary_contact_id is None


async def test_set_primary_contact_rejects_a_person_from_another_company(db_session):
    owner = await make_user(db_session, "cross@people.test")
    company_a = await _make_company(db_session, owner, "a.com")
    company_b = await _make_company(db_session, owner, "b.com")
    [person_in_b] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company_b.id, people=[JANE]
    )

    with pytest.raises(AppError) as exc_info:
        await people_records_service.set_primary_contact(
            db_session, user_id=owner, company_id=company_a.id, person_id=person_in_b.id
        )

    assert exc_info.value.status_code == 404
    # the company itself must be untouched by the rejected attempt
    company = await companies_db.get_company(db_session, user_id=owner, company_id=company_a.id)
    assert company.primary_contact_id is None


# --------------------------------------------------------------------------
# contacts board: cross-company list and detail
# --------------------------------------------------------------------------

JOHN = Person(name="John Smith", role_category=PersonRole.recruiter, source="team-page")


async def test_list_people_spans_every_company_the_owner_has(db_session):
    owner = await make_user(db_session, "list@people.test")
    company_a = await _make_company(db_session, owner, "a-list.com")
    company_b = await _make_company(db_session, owner, "b-list.com")
    await people_db.upsert_people(db_session, user_id=owner, company_id=company_a.id, people=[JANE])
    await people_db.upsert_people(db_session, user_id=owner, company_id=company_b.id, people=[JOHN])

    listed = await people_records_service.list_people(
        db_session, user_id=owner, stage=None, page=1, page_size=25
    )

    assert listed.total == 2
    domains = {item.company_domain for item in listed.items}
    assert domains == {"a-list.com", "b-list.com"}


async def test_list_people_filters_by_stage(db_session):
    owner = await make_user(db_session, "filter@people.test")
    company = await _make_company(db_session, owner, "filter.com")
    [jane, john] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE, JOHN]
    )
    await people_records_service.update_person_stage(
        db_session, user_id=owner, person_id=jane.id, new_stage=PersonStage.contacted
    )

    only_contacted = await people_records_service.list_people(
        db_session, user_id=owner, stage=PersonStage.contacted, page=1, page_size=25
    )

    assert [item.name for item in only_contacted.items] == ["Jane Doe"]


async def test_list_people_is_scoped_to_the_owner(db_session):
    owner = await make_user(db_session, "mine-list@people.test")
    other = await make_user(db_session, "notmine-list@people.test")
    company = await _make_company(db_session, owner, "scoped.com")
    await people_db.upsert_people(db_session, user_id=owner, company_id=company.id, people=[JANE])

    listed = await people_records_service.list_people(
        db_session, user_id=other, stage=None, page=1, page_size=25
    )

    assert listed.total == 0


async def test_get_person_detail_carries_company_context(db_session):
    owner = await make_user(db_session, "detail@people.test")
    company = await _make_company(db_session, owner, "detail.com", homepage_title="Detail Inc")
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )

    detail = await people_records_service.get_person_detail(
        db_session, user_id=owner, person_id=person.id
    )

    assert detail.name == "Jane Doe"
    assert detail.company_domain == "detail.com"
    assert detail.company_homepage_title == "Detail Inc"


async def test_get_person_detail_404s_for_someone_elses_person(db_session):
    owner = await make_user(db_session, "detail-owner@people.test")
    other = await make_user(db_session, "detail-other@people.test")
    company = await _make_company(db_session, owner, "private-detail.com")
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )

    with pytest.raises(AppError) as exc_info:
        await people_records_service.get_person_detail(
            db_session, user_id=other, person_id=person.id
        )

    assert exc_info.value.status_code == 404


# --------------------------------------------------------------------------
# on-demand Apollo enrichment ("Find with Apollo" on the person profile)
# --------------------------------------------------------------------------


def _connected(monkeypatch, token: str = "the-token") -> None:
    async def fake_token(db, *, user_id):
        return token

    monkeypatch.setattr(
        people_records_service.connections_service, "get_valid_apollo_access_token", fake_token
    )


async def test_enrich_person_fills_missing_email_and_linkedin(db_session, monkeypatch):
    owner = await make_user(db_session, "enrich1@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )
    _connected(monkeypatch)

    async def fake_match_person(**kwargs):
        assert kwargs["access_token"] == "the-token"
        return ApolloMatch(email="jane@acme.com", linkedin_url="https://linkedin.com/in/jane")

    monkeypatch.setattr(people_records_service, "match_person", fake_match_person)

    updated = await people_records_service.enrich_person(
        db_session, user_id=owner, person_id=person.id
    )

    assert updated.email == "jane@acme.com"
    assert updated.linkedin_url == "https://linkedin.com/in/jane"
    assert updated.source == "team-page+apollo"


async def test_enrich_person_never_overwrites_an_existing_email(db_session, monkeypatch):
    owner = await make_user(db_session, "enrich2@people.test")
    company = await _make_company(db_session, owner)
    with_email = JANE.model_copy(update={"email": "already-known@acme.com"})
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[with_email]
    )
    _connected(monkeypatch)

    async def fake_match_person(**kwargs):
        return ApolloMatch(email="different@acme.com", linkedin_url="https://linkedin.com/in/jane")

    monkeypatch.setattr(people_records_service, "match_person", fake_match_person)

    updated = await people_records_service.enrich_person(
        db_session, user_id=owner, person_id=person.id
    )

    assert updated.email == "already-known@acme.com"
    assert updated.linkedin_url == "https://linkedin.com/in/jane"


async def test_enrich_person_returns_unchanged_when_apollo_finds_nothing_new(
    db_session, monkeypatch
):
    owner = await make_user(db_session, "enrich3@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )
    _connected(monkeypatch)

    async def fake_match_person(**kwargs):
        return ApolloMatch(email=None, linkedin_url=None)

    monkeypatch.setattr(people_records_service, "match_person", fake_match_person)

    updated = await people_records_service.enrich_person(
        db_session, user_id=owner, person_id=person.id
    )

    assert updated.email is None
    assert updated.source == "team-page"


async def test_enrich_person_without_a_connected_apollo_account_raises(db_session, monkeypatch):
    owner = await make_user(db_session, "enrich4@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )

    async def not_connected(db, *, user_id):
        return None

    monkeypatch.setattr(
        people_records_service.connections_service, "get_valid_apollo_access_token", not_connected
    )

    with pytest.raises(AppError) as exc_info:
        await people_records_service.enrich_person(db_session, user_id=owner, person_id=person.id)

    assert exc_info.value.code == "apollo_not_connected"


async def test_enrich_person_surfaces_a_rejected_request_distinctly(db_session, monkeypatch):
    """A 4xx from Apollo (almost always a missing OAuth scope) gets its own
    code and an actionable message, not folded into the generic
    "could not be reached" case a real network failure gets."""
    owner = await make_user(db_session, "enrich6@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )
    _connected(monkeypatch)

    async def rejected_match_person(**kwargs):
        request = httpx.Request("POST", "https://api.apollo.io/api/v1/people/match")
        response = httpx.Response(403, json={"error_code": "API_INACCESSIBLE"}, request=request)
        raise httpx.HTTPStatusError("403", request=request, response=response)

    monkeypatch.setattr(people_records_service, "match_person", rejected_match_person)

    with pytest.raises(AppError) as exc_info:
        await people_records_service.enrich_person(db_session, user_id=owner, person_id=person.id)

    assert exc_info.value.code == "apollo_enrich_rejected"
    assert "403" in exc_info.value.message


async def test_enrich_person_surfaces_an_unreachable_apollo(db_session, monkeypatch):
    owner = await make_user(db_session, "enrich5@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )
    _connected(monkeypatch)

    async def broken_match_person(**kwargs):
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(people_records_service, "match_person", broken_match_person)

    with pytest.raises(AppError) as exc_info:
        await people_records_service.enrich_person(db_session, user_id=owner, person_id=person.id)

    assert exc_info.value.code == "apollo_enrich_failed"
