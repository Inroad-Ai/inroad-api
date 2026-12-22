"""Tests for the persisted people table: upsert idempotency on re-research,
stage transitions, and setting a company's primary contact - against the
real Postgres test database (see conftest.py's db_session fixture), each
test in its own rolled-back transaction.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import people as people_db
from app.schemas.dossier import EmailStatus, Person, PersonRole
from app.schemas.people import PersonStage
from app.services import people_records as people_records_service
from app.services.connectors.contact_match import ContactMatch
from tests.goal_helpers import goal_id_for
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
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )

    assert len(rows) == 1
    assert rows[0].name == "Jane Doe"
    assert rows[0].role_category == "founder"
    assert rows[0].stage == PersonStage.found.value


async def test_re_upserting_the_same_person_updates_the_row_not_duplicates_it(db_session):
    owner = await make_user(db_session, "reupsert@people.test")
    company = await _make_company(db_session, owner)

    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )
    updated_jane = JANE.model_copy(update={"title": "Co-CEO"})
    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[updated_jane],
        goal_id=await goal_id_for(db_session, owner),
    )

    rows = await people_db.list_people_for_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert len(rows) == 1
    assert rows[0].title == "Co-CEO"


async def test_re_research_without_an_email_keeps_the_enriched_one(db_session):
    owner = await make_user(db_session, "keep-email@people.test")
    company = await _make_company(db_session, owner)
    enriched = JANE.model_copy(
        update={
            "email": "jane@acme.com",
            "linkedin_url": "https://linkedin.com/in/jane",
            "source": "team-page+hunter",
        }
    )
    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[enriched],
        goal_id=await goal_id_for(db_session, owner),
    )

    bare = JANE.model_copy(update={"title": None})
    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[bare],
        goal_id=await goal_id_for(db_session, owner),
    )

    [row] = await people_db.list_people_for_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert row.email == "jane@acme.com"
    assert row.linkedin_url == "https://linkedin.com/in/jane"
    assert row.title == "CEO"
    assert row.source == "team-page+hunter"


async def test_a_newly_found_email_replaces_the_stored_one_and_its_source(db_session):
    owner = await make_user(db_session, "new-email@people.test")
    company = await _make_company(db_session, owner)
    old = JANE.model_copy(update={"email": "old@acme.com", "source": "team-page+hunter"})
    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[old],
        goal_id=await goal_id_for(db_session, owner),
    )

    published = JANE.model_copy(update={"email": "jane@acme.com", "source": "team-page"})
    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[published],
        goal_id=await goal_id_for(db_session, owner),
    )

    [row] = await people_db.list_people_for_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert row.email == "jane@acme.com"
    assert row.source == "team-page"


async def test_re_upserting_does_not_reset_stage_or_contacted_at(db_session):
    owner = await make_user(db_session, "preserve@people.test")
    company = await _make_company(db_session, owner)

    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )
    await people_records_service.update_person_stage(
        db_session,
        user_id=owner,
        person_id=person.id,
        new_stage=PersonStage.contacted,
        goal_id=await goal_id_for(db_session, owner),
    )

    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )

    reread = await people_db.get_person(
        db_session, user_id=owner, person_id=person.id, goal_id=await goal_id_for(db_session, owner)
    )
    assert reread.stage == PersonStage.contacted.value
    assert reread.contacted_at is not None


async def test_upsert_is_case_insensitive_on_name(db_session):
    owner = await make_user(db_session, "case@people.test")
    company = await _make_company(db_session, owner)

    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )
    lowercase_jane = JANE.model_copy(update={"name": "jane doe"})
    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[lowercase_jane],
        goal_id=await goal_id_for(db_session, owner),
    )

    rows = await people_db.list_people_for_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert len(rows) == 1


# --------------------------------------------------------------------------
# stage transitions
# --------------------------------------------------------------------------


async def test_first_move_to_contacted_sets_contacted_at(db_session):
    owner = await make_user(db_session, "stage@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )

    updated = await people_records_service.update_person_stage(
        db_session,
        user_id=owner,
        person_id=person.id,
        new_stage=PersonStage.contacted,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert updated.contacted_at is not None


async def test_re_entering_contacted_does_not_move_the_timestamp(db_session):
    owner = await make_user(db_session, "restage@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )

    first = await people_records_service.update_person_stage(
        db_session,
        user_id=owner,
        person_id=person.id,
        new_stage=PersonStage.contacted,
        goal_id=await goal_id_for(db_session, owner),
    )
    await people_records_service.update_person_stage(
        db_session,
        user_id=owner,
        person_id=person.id,
        new_stage=PersonStage.replied,
        goal_id=await goal_id_for(db_session, owner),
    )
    back_to_contacted = await people_records_service.update_person_stage(
        db_session,
        user_id=owner,
        person_id=person.id,
        new_stage=PersonStage.contacted,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert back_to_contacted.contacted_at == first.contacted_at


async def test_updating_an_unknown_person_404s(db_session):
    owner = await make_user(db_session, "unknown@people.test")

    with pytest.raises(AppError) as exc_info:
        await people_records_service.update_person_stage(
            db_session,
            user_id=owner,
            person_id=uuid.uuid4(),
            new_stage=PersonStage.contacted,
            goal_id=await goal_id_for(db_session, owner),
        )

    assert exc_info.value.status_code == 404


async def test_updating_someone_elses_person_404s(db_session):
    owner = await make_user(db_session, "mine@people.test")
    other = await make_user(db_session, "notmine@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )

    with pytest.raises(AppError) as exc_info:
        await people_records_service.update_person_stage(
            db_session,
            user_id=other,
            person_id=person.id,
            new_stage=PersonStage.contacted,
            goal_id=await goal_id_for(db_session, other),
        )

    assert exc_info.value.status_code == 404


# --------------------------------------------------------------------------
# primary contact
# --------------------------------------------------------------------------


async def test_set_primary_contact_happy_path(db_session):
    owner = await make_user(db_session, "primary@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )

    updated = await people_records_service.set_primary_contact(
        db_session,
        user_id=owner,
        company_id=company.id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert updated.primary_contact_id == person.id


async def test_set_primary_contact_to_none_clears_it(db_session):
    owner = await make_user(db_session, "clear@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )
    await people_records_service.set_primary_contact(
        db_session,
        user_id=owner,
        company_id=company.id,
        person_id=person.id,
        goal_id=await goal_id_for(db_session, owner),
    )

    cleared = await people_records_service.set_primary_contact(
        db_session,
        user_id=owner,
        company_id=company.id,
        person_id=None,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert cleared.primary_contact_id is None


async def test_set_primary_contact_rejects_a_person_from_another_company(db_session):
    owner = await make_user(db_session, "cross@people.test")
    company_a = await _make_company(db_session, owner, "a.com")
    company_b = await _make_company(db_session, owner, "b.com")
    [person_in_b] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company_b.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )

    with pytest.raises(AppError) as exc_info:
        await people_records_service.set_primary_contact(
            db_session,
            user_id=owner,
            company_id=company_a.id,
            person_id=person_in_b.id,
            goal_id=await goal_id_for(db_session, owner),
        )

    assert exc_info.value.status_code == 404
    # the company itself must be untouched by the rejected attempt
    company = await companies_db.get_company(
        db_session,
        user_id=owner,
        company_id=company_a.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert company.primary_contact_id is None


# --------------------------------------------------------------------------
# contacts board: cross-company list and detail
# --------------------------------------------------------------------------

JOHN = Person(name="John Smith", role_category=PersonRole.recruiter, source="team-page")


async def test_list_people_spans_every_company_the_owner_has(db_session):
    owner = await make_user(db_session, "list@people.test")
    company_a = await _make_company(db_session, owner, "a-list.com")
    company_b = await _make_company(db_session, owner, "b-list.com")
    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company_a.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )
    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company_b.id,
        people=[JOHN],
        goal_id=await goal_id_for(db_session, owner),
    )

    listed = await people_records_service.list_people(
        db_session,
        user_id=owner,
        stage=None,
        page=1,
        page_size=25,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert listed.total == 2
    domains = {item.company_domain for item in listed.items}
    assert domains == {"a-list.com", "b-list.com"}


async def test_list_people_filters_by_stage(db_session):
    owner = await make_user(db_session, "filter@people.test")
    company = await _make_company(db_session, owner, "filter.com")
    [jane, john] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE, JOHN],
        goal_id=await goal_id_for(db_session, owner),
    )
    await people_records_service.update_person_stage(
        db_session,
        user_id=owner,
        person_id=jane.id,
        new_stage=PersonStage.contacted,
        goal_id=await goal_id_for(db_session, owner),
    )

    only_contacted = await people_records_service.list_people(
        db_session,
        user_id=owner,
        stage=PersonStage.contacted,
        page=1,
        page_size=25,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert [item.name for item in only_contacted.items] == ["Jane Doe"]


async def test_list_people_is_scoped_to_the_owner(db_session):
    owner = await make_user(db_session, "mine-list@people.test")
    other = await make_user(db_session, "notmine-list@people.test")
    company = await _make_company(db_session, owner, "scoped.com")
    await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )

    listed = await people_records_service.list_people(
        db_session,
        user_id=other,
        stage=None,
        page=1,
        page_size=25,
        goal_id=await goal_id_for(db_session, other),
    )

    assert listed.total == 0


async def test_get_person_detail_carries_company_context(db_session):
    owner = await make_user(db_session, "detail@people.test")
    company = await _make_company(db_session, owner, "detail.com", homepage_title="Detail Inc")
    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )

    detail = await people_records_service.get_person_detail(
        db_session, user_id=owner, person_id=person.id, goal_id=await goal_id_for(db_session, owner)
    )

    assert detail.name == "Jane Doe"
    assert detail.company_domain == "detail.com"
    assert detail.company_homepage_title == "Detail Inc"


async def test_get_person_detail_404s_for_someone_elses_person(db_session):
    owner = await make_user(db_session, "detail-owner@people.test")
    other = await make_user(db_session, "detail-other@people.test")
    company = await _make_company(db_session, owner, "private-detail.com")
    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )

    with pytest.raises(AppError) as exc_info:
        await people_records_service.get_person_detail(
            db_session,
            user_id=other,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, other),
        )

    assert exc_info.value.status_code == 404


# --------------------------------------------------------------------------
# on-demand enrichment ("Find contact info" on the person profile) -
# enrich_person's own logic only: gap-filling rules and source tagging.
# Which connector actually gets used, ordering, and error shaping are
# find_contact_info/waterfall's job - see test_enrichment.py.
# --------------------------------------------------------------------------


def _find_contact_info_returns(
    monkeypatch, match: ContactMatch | None, provider: str | None
) -> None:
    async def fake(db, *, user_id, name, organization_name, domain):
        return match, provider

    monkeypatch.setattr(people_records_service, "find_contact_info", fake)


async def test_enrich_person_fills_missing_email_and_linkedin(db_session, monkeypatch):
    owner = await make_user(db_session, "enrich1@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )
    _find_contact_info_returns(
        monkeypatch,
        ContactMatch(email="jane@acme.com", linkedin_url="https://linkedin.com/in/jane"),
        "hunter",
    )

    result = await people_records_service.enrich_person(
        db_session, user_id=owner, person_id=person.id, goal_id=await goal_id_for(db_session, owner)
    )

    updated = result.person
    assert result.found is True
    assert updated.email == "jane@acme.com"
    assert updated.linkedin_url == "https://linkedin.com/in/jane"
    assert updated.source == "team-page+hunter"
    assert updated.email_status == "unknown"
    assert updated.email_provider == "hunter"
    assert updated.email_checked_at is not None


async def test_enrich_person_never_overwrites_an_existing_email(db_session, monkeypatch):
    owner = await make_user(db_session, "enrich2@people.test")
    company = await _make_company(db_session, owner)
    with_email = JANE.model_copy(update={"email": "already-known@acme.com"})
    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[with_email],
        goal_id=await goal_id_for(db_session, owner),
    )
    _find_contact_info_returns(
        monkeypatch,
        ContactMatch(email="different@acme.com", linkedin_url="https://linkedin.com/in/jane"),
        "apollo",
    )

    result = await people_records_service.enrich_person(
        db_session, user_id=owner, person_id=person.id, goal_id=await goal_id_for(db_session, owner)
    )

    assert result.person.email == "already-known@acme.com"
    assert result.person.linkedin_url == "https://linkedin.com/in/jane"


async def test_enrich_person_reports_not_found_when_nothing_new_is_found(db_session, monkeypatch):
    owner = await make_user(db_session, "enrich3@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )
    _find_contact_info_returns(monkeypatch, None, None)

    result = await people_records_service.enrich_person(
        db_session, user_id=owner, person_id=person.id, goal_id=await goal_id_for(db_session, owner)
    )

    assert result.found is False
    assert result.person.email is None
    assert result.person.source == "team-page"


async def test_enrich_person_propagates_errors_from_find_contact_info(db_session, monkeypatch):
    """enrich_person doesn't reshape errors itself anymore - find_contact_info/
    waterfall already raise a properly-coded AppError, this just has to not
    swallow it."""
    owner = await make_user(db_session, "enrich4@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )

    async def fake_find_contact_info(db, *, user_id, name, organization_name, domain):
        raise AppError(
            "no_enrichment_provider_connected", "Connect a connector first", status_code=400
        )

    monkeypatch.setattr(people_records_service, "find_contact_info", fake_find_contact_info)

    with pytest.raises(AppError) as exc_info:
        await people_records_service.enrich_person(
            db_session,
            user_id=owner,
            person_id=person.id,
            goal_id=await goal_id_for(db_session, owner),
        )

    assert exc_info.value.code == "no_enrichment_provider_connected"


async def test_enrich_person_stores_the_providers_verdict_with_the_email(db_session, monkeypatch):
    owner = await make_user(db_session, "enrich-trust@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session,
        user_id=owner,
        company_id=company.id,
        people=[JANE],
        goal_id=await goal_id_for(db_session, owner),
    )
    _find_contact_info_returns(
        monkeypatch,
        ContactMatch(
            email="jane@acme.com",
            linkedin_url=None,
            email_status=EmailStatus.accept_all,
            email_confidence=61,
        ),
        "hunter",
    )

    result = await people_records_service.enrich_person(
        db_session, user_id=owner, person_id=person.id, goal_id=await goal_id_for(db_session, owner)
    )

    assert (
        result.person.email_status,
        result.person.email_confidence,
        result.person.email_provider,
    ) == ("accept_all", 61, "hunter")


async def test_a_people_list_says_how_much_can_be_said_to_each_person(db_session):
    from app.pipelines.meet_people.models.meet_people import PersonSource

    owner = await make_user(db_session, "chips@people.test")
    company = await _make_company(db_session, owner, "chips.com")
    goal_id = await goal_id_for(db_session, owner)
    [jane, john] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE, JOHN], goal_id=goal_id
    )
    db_session.add(
        PersonSource(
            user_id=owner,
            person_id=jane.id,
            kind="github",
            url="https://g.example/jane",
            quote="Jane. Builds things. Repositories: engine (Rust, 4k stars).",
        )
    )
    await db_session.commit()

    listed = await people_records_service.list_people(
        db_session, user_id=owner, stage=None, page=1, page_size=25, goal_id=goal_id
    )

    by_name = {item.name: item.evidence for item in listed.items}
    assert by_name[jane.name].status == "ready" and by_name[jane.name].strength == 3
    assert by_name[john.name].status in ("thin", "needs_context")
