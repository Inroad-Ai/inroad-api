"""Tests for the persisted people table: upsert idempotency on re-research,
stage transitions, and setting a company's primary contact - against the
real Postgres test database (see conftest.py's db_session fixture), each
test in its own rolled-back transaction.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.core.errors import AppError
from app.db import companies as companies_db
from app.db import people as people_db
from app.schemas.dossier import Person, PersonRole
from app.schemas.people import PersonFilters, PersonSort, PersonStage
from app.services import people_records as people_records_service
from app.services.connectors.contact_match import ContactMatch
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
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )
    _find_contact_info_returns(
        monkeypatch,
        ContactMatch(email="jane@acme.com", linkedin_url="https://linkedin.com/in/jane"),
        "hunter",
    )

    updated = await people_records_service.enrich_person(
        db_session, user_id=owner, person_id=person.id
    )

    assert updated.email == "jane@acme.com"
    assert updated.linkedin_url == "https://linkedin.com/in/jane"
    assert updated.source == "team-page+hunter"


async def test_enrich_person_never_overwrites_an_existing_email(db_session, monkeypatch):
    owner = await make_user(db_session, "enrich2@people.test")
    company = await _make_company(db_session, owner)
    with_email = JANE.model_copy(update={"email": "already-known@acme.com"})
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[with_email]
    )
    _find_contact_info_returns(
        monkeypatch,
        ContactMatch(email="different@acme.com", linkedin_url="https://linkedin.com/in/jane"),
        "apollo",
    )

    updated = await people_records_service.enrich_person(
        db_session, user_id=owner, person_id=person.id
    )

    assert updated.email == "already-known@acme.com"
    assert updated.linkedin_url == "https://linkedin.com/in/jane"


async def test_enrich_person_returns_unchanged_when_nothing_new_is_found(db_session, monkeypatch):
    owner = await make_user(db_session, "enrich3@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )
    _find_contact_info_returns(monkeypatch, None, None)

    updated = await people_records_service.enrich_person(
        db_session, user_id=owner, person_id=person.id
    )

    assert updated.email is None
    assert updated.source == "team-page"


async def test_enrich_person_propagates_errors_from_find_contact_info(db_session, monkeypatch):
    """enrich_person doesn't reshape errors itself anymore - find_contact_info/
    waterfall already raise a properly-coded AppError, this just has to not
    swallow it."""
    owner = await make_user(db_session, "enrich4@people.test")
    company = await _make_company(db_session, owner)
    [person] = await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=[JANE]
    )

    async def fake_find_contact_info(db, *, user_id, name, organization_name, domain):
        raise AppError(
            "no_enrichment_provider_connected", "Connect a connector first", status_code=400
        )

    monkeypatch.setattr(people_records_service, "find_contact_info", fake_find_contact_info)

    with pytest.raises(AppError) as exc_info:
        await people_records_service.enrich_person(db_session, user_id=owner, person_id=person.id)

    assert exc_info.value.code == "no_enrichment_provider_connected"


# --------------------------------------------------------------------------
# contacts board: filters, sort and paging
# --------------------------------------------------------------------------


async def _list(db_session, owner, **overrides):
    params = {"stage": None, "page": 1, "page_size": 25, **overrides}
    return await people_records_service.list_people(db_session, user_id=owner, **params)


async def _seed(db_session, owner, company, *people):
    return await people_db.upsert_people(
        db_session, user_id=owner, company_id=company.id, people=list(people)
    )


async def _set_contacted_at(db_session, owner, person, when):
    await people_db.update_person(
        db_session,
        user_id=owner,
        person_id=person.id,
        values={"stage": "contacted", "contacted_at": when},
    )


async def test_search_matches_name_title_and_company_domain(db_session):
    owner = await make_user(db_session, "search@people.test")
    stripe = await _make_company(db_session, owner, "stripe.com")
    acme = await _make_company(db_session, owner, "acme.com")
    await _seed(
        db_session,
        owner,
        stripe,
        Person(name="Jane Doe", role_category=PersonRole.founder, title="CEO", source="x"),
        Person(
            name="John Smith",
            role_category=PersonRole.recruiter,
            title="Talent Partner",
            source="x",
        ),
    )
    await _seed(
        db_session, owner, acme, Person(name="Zed Zee", role_category=PersonRole.hr, source="x")
    )

    by_name = await _list(db_session, owner, filters=PersonFilters(search="JANE"))
    by_title = await _list(db_session, owner, filters=PersonFilters(search="talent"))
    by_domain = await _list(db_session, owner, filters=PersonFilters(search="stripe"))

    assert [item.name for item in by_name.items] == ["Jane Doe"]
    assert [item.name for item in by_title.items] == ["John Smith"]
    assert {item.name for item in by_domain.items} == {"Jane Doe", "John Smith"}
    assert by_domain.total == 2


async def test_search_treats_like_wildcards_literally(db_session):
    owner = await make_user(db_session, "wildcard@people.test")
    company = await _make_company(db_session, owner, "wild.com")
    await _seed(
        db_session,
        owner,
        company,
        Person(name="Al_Bo", role_category=PersonRole.employee, source="x"),
        Person(name="Alxbo", role_category=PersonRole.employee, source="x"),
    )

    underscore = await _list(db_session, owner, filters=PersonFilters(search="al_bo"))
    percent = await _list(db_session, owner, filters=PersonFilters(search="%"))

    assert [item.name for item in underscore.items] == ["Al_Bo"]
    assert percent.total == 0


async def test_list_filters_by_role(db_session):
    owner = await make_user(db_session, "role@people.test")
    company = await _make_company(db_session, owner, "role.com")
    await _seed(db_session, owner, company, JANE, JOHN)

    recruiters = await _list(db_session, owner, role=PersonRole.recruiter)

    assert [item.name for item in recruiters.items] == ["John Smith"]


async def test_list_filters_by_company(db_session):
    owner = await make_user(db_session, "bycompany@people.test")
    company_a = await _make_company(db_session, owner, "a-co.com")
    company_b = await _make_company(db_session, owner, "b-co.com")
    await _seed(db_session, owner, company_a, JANE)
    await _seed(db_session, owner, company_b, JOHN)

    only_b = await _list(db_session, owner, filters=PersonFilters(company_id=company_b.id))

    assert [item.name for item in only_b.items] == ["John Smith"]


async def test_has_email_filter_treats_blank_email_as_missing(db_session):
    owner = await make_user(db_session, "email@people.test")
    company = await _make_company(db_session, owner, "email.com")
    await _seed(
        db_session,
        owner,
        company,
        Person(name="Has Email", role_category=PersonRole.hr, email="a@email.com", source="x"),
        Person(name="Blank Email", role_category=PersonRole.hr, email="   ", source="x"),
        Person(name="No Email", role_category=PersonRole.hr, source="x"),
    )

    with_email = await _list(db_session, owner, filters=PersonFilters(has_email=True))
    without_email = await _list(db_session, owner, filters=PersonFilters(has_email=False))

    assert [item.name for item in with_email.items] == ["Has Email"]
    assert {item.name for item in without_email.items} == {"Blank Email", "No Email"}


async def test_contacted_before_keeps_only_people_contacted_earlier(db_session):
    owner = await make_user(db_session, "before@people.test")
    company = await _make_company(db_session, owner, "before.com")
    [old, recent, _never] = await _seed(
        db_session,
        owner,
        company,
        Person(name="Old Contact", role_category=PersonRole.hr, source="x"),
        Person(name="Recent Contact", role_category=PersonRole.hr, source="x"),
        Person(name="Never Contacted", role_category=PersonRole.hr, source="x"),
    )
    now = datetime.now(UTC)
    await _set_contacted_at(db_session, owner, old, now - timedelta(days=10))
    await _set_contacted_at(db_session, owner, recent, now - timedelta(days=1))
    cutoff = now - timedelta(days=5)

    overdue = await _list(db_session, owner, stage=PersonStage.contacted, contacted_before=cutoff)
    naive = await _list(
        db_session,
        owner,
        stage=PersonStage.contacted,
        contacted_before=cutoff.replace(tzinfo=None),
    )

    assert [item.name for item in overdue.items] == ["Old Contact"]
    assert [item.name for item in naive.items] == ["Old Contact"]


async def test_total_and_paging_follow_the_filters(db_session):
    owner = await make_user(db_session, "paging@people.test")
    company = await _make_company(db_session, owner, "paging.com")
    await _seed(
        db_session,
        owner,
        company,
        *[
            Person(name=f"Recruiter {n}", role_category=PersonRole.recruiter, source="x")
            for n in range(3)
        ],
        Person(name="Founder", role_category=PersonRole.founder, source="x"),
    )

    second_page = await _list(
        db_session, owner, role=PersonRole.recruiter, page=2, page_size=2, sort=PersonSort.name_asc
    )

    assert second_page.total == 3
    assert [item.name for item in second_page.items] == ["Recruiter 2"]


async def test_sort_by_name_ignores_case(db_session):
    owner = await make_user(db_session, "namesort@people.test")
    company = await _make_company(db_session, owner, "namesort.com")
    await _seed(
        db_session,
        owner,
        company,
        Person(name="bob", role_category=PersonRole.hr, source="x"),
        Person(name="Alice", role_category=PersonRole.hr, source="x"),
        Person(name="carol", role_category=PersonRole.hr, source="x"),
    )

    ascending = await _list(db_session, owner, sort=PersonSort.name_asc)
    descending = await _list(db_session, owner, sort=PersonSort.name_desc)

    assert [item.name for item in ascending.items] == ["Alice", "bob", "carol"]
    assert [item.name for item in descending.items] == ["carol", "bob", "Alice"]


async def test_sort_by_contacted_puts_longest_waiting_first_and_never_contacted_last(db_session):
    owner = await make_user(db_session, "contactsort@people.test")
    company = await _make_company(db_session, owner, "contactsort.com")
    [older, newer, _never] = await _seed(
        db_session,
        owner,
        company,
        Person(name="Older", role_category=PersonRole.hr, source="x"),
        Person(name="Newer", role_category=PersonRole.hr, source="x"),
        Person(name="Never", role_category=PersonRole.hr, source="x"),
    )
    now = datetime.now(UTC)
    await _set_contacted_at(db_session, owner, older, now - timedelta(days=9))
    await _set_contacted_at(db_session, owner, newer, now - timedelta(days=2))

    listed = await _list(db_session, owner, sort=PersonSort.contacted_asc)

    assert [item.name for item in listed.items] == ["Older", "Newer", "Never"]


async def test_filters_never_surface_another_users_people(db_session):
    owner = await make_user(db_session, "ownerfilter@people.test")
    other = await make_user(db_session, "otherfilter@people.test")
    company = await _make_company(db_session, owner, "ownerfilter.com")
    await _seed(db_session, owner, company, JANE)

    listed = await _list(
        db_session,
        other,
        role=PersonRole.founder,
        filters=PersonFilters(search="jane", has_email=False),
    )

    assert listed.total == 0
    assert listed.items == []


async def test_filters_combine(db_session):
    owner = await make_user(db_session, "combine@people.test")
    company = await _make_company(db_session, owner, "combine.com")
    await _seed(
        db_session,
        owner,
        company,
        Person(
            name="Match Me",
            role_category=PersonRole.recruiter,
            email="m@combine.com",
            source="x",
        ),
        Person(name="Match No Email", role_category=PersonRole.recruiter, source="x"),
        Person(
            name="Match Wrong Role",
            role_category=PersonRole.founder,
            email="w@combine.com",
            source="x",
        ),
    )

    listed = await _list(
        db_session,
        owner,
        role=PersonRole.recruiter,
        filters=PersonFilters(search="match", has_email=True),
    )

    assert [item.name for item in listed.items] == ["Match Me"]


async def test_summary_counts_every_role_and_stage_including_zeros(db_session):
    owner = await make_user(db_session, "summary@people.test")
    company = await _make_company(db_session, owner, "summary.com")
    [jane, _john] = await _seed(db_session, owner, company, JANE, JOHN)
    await people_records_service.update_person_stage(
        db_session, user_id=owner, person_id=jane.id, new_stage=PersonStage.contacted
    )

    summary = await people_records_service.summarize_people(
        db_session, user_id=owner, filters=PersonFilters()
    )

    assert summary.by_role[PersonRole.founder] == 1
    assert summary.by_role[PersonRole.recruiter] == 1
    assert summary.by_role[PersonRole.hr] == 0
    assert summary.by_stage[PersonStage.found] == 1
    assert summary.by_stage[PersonStage.contacted] == 1
    assert summary.by_stage[PersonStage.closed] == 0
    assert set(summary.by_role) == set(PersonRole)
    assert set(summary.by_stage) == set(PersonStage)


async def test_summary_honours_the_shared_filters(db_session):
    owner = await make_user(db_session, "summaryfilter@people.test")
    company_a = await _make_company(db_session, owner, "summary-a.com")
    company_b = await _make_company(db_session, owner, "summary-b.com")
    await _seed(
        db_session,
        owner,
        company_a,
        Person(name="Jane Doe", role_category=PersonRole.founder, email="j@a.com", source="x"),
    )
    await _seed(db_session, owner, company_b, JOHN)

    by_company = await people_records_service.summarize_people(
        db_session, user_id=owner, filters=PersonFilters(company_id=company_a.id)
    )
    with_email = await people_records_service.summarize_people(
        db_session, user_id=owner, filters=PersonFilters(has_email=True)
    )
    searched = await people_records_service.summarize_people(
        db_session, user_id=owner, filters=PersonFilters(search="john")
    )

    assert by_company.by_role[PersonRole.founder] == 1
    assert by_company.by_role[PersonRole.recruiter] == 0
    assert with_email.by_role[PersonRole.founder] == 1
    assert with_email.by_role[PersonRole.recruiter] == 0
    assert searched.by_role[PersonRole.recruiter] == 1
    assert searched.by_role[PersonRole.founder] == 0


async def test_summary_is_scoped_to_the_owner(db_session):
    owner = await make_user(db_session, "summaryowner@people.test")
    other = await make_user(db_session, "summaryother@people.test")
    company = await _make_company(db_session, owner, "summaryowner.com")
    await _seed(db_session, owner, company, JANE)

    summary = await people_records_service.summarize_people(
        db_session, user_id=other, filters=PersonFilters()
    )

    assert sum(summary.by_role.values()) == 0
    assert sum(summary.by_stage.values()) == 0


async def _by_company(db_session, owner, **overrides):
    params = {"filters": PersonFilters(), "role": None, "page": 1, "page_size": 10, **overrides}
    return await people_records_service.list_people_by_company(db_session, user_id=owner, **params)


async def test_by_company_groups_people_under_their_company_in_order(db_session):
    owner = await make_user(db_session, "group@people.test")
    zed = await _make_company(db_session, owner, "zed.com", homepage_title="Zed")
    acme = await _make_company(db_session, owner, "acme.com", logo_url="https://acme.com/l.png")
    await _seed(db_session, owner, zed, JANE)
    await _seed(
        db_session,
        owner,
        acme,
        Person(name="bob", role_category=PersonRole.hr, source="x"),
        Person(name="Alice", role_category=PersonRole.hr, source="x"),
    )

    grouped = await _by_company(db_session, owner)

    assert [group.company_domain for group in grouped.items] == ["acme.com", "zed.com"]
    assert [person.name for person in grouped.items[0].people] == ["Alice", "bob"]
    assert grouped.items[0].logo_url == "https://acme.com/l.png"
    assert grouped.items[1].homepage_title == "Zed"
    assert grouped.total == 2


async def test_by_company_leaves_out_companies_with_no_matching_people(db_session):
    owner = await make_user(db_session, "groupempty@people.test")
    with_people = await _make_company(db_session, owner, "has-people.com")
    await _make_company(db_session, owner, "no-people.com")
    await _seed(db_session, owner, with_people, JANE)

    grouped = await _by_company(db_session, owner)

    assert [group.company_domain for group in grouped.items] == ["has-people.com"]
    assert grouped.total == 1


async def test_by_company_role_filter_limits_both_companies_and_people(db_session):
    owner = await make_user(db_session, "grouprole@people.test")
    company_a = await _make_company(db_session, owner, "a-role.com")
    company_b = await _make_company(db_session, owner, "b-role.com")
    await _seed(db_session, owner, company_a, JANE, JOHN)
    await _seed(db_session, owner, company_b, JANE.model_copy(update={"name": "Only Founder"}))

    recruiters = await _by_company(db_session, owner, role=PersonRole.recruiter)

    assert [group.company_domain for group in recruiters.items] == ["a-role.com"]
    assert [person.name for person in recruiters.items[0].people] == ["John Smith"]
    assert recruiters.total == 1


async def test_by_company_search_by_name_shows_only_matching_people(db_session):
    owner = await make_user(db_session, "groupsearch@people.test")
    company = await _make_company(db_session, owner, "groupsearch.com")
    await _seed(db_session, owner, company, JANE, JOHN)

    by_name = await _by_company(db_session, owner, filters=PersonFilters(search="jane"))
    by_domain = await _by_company(db_session, owner, filters=PersonFilters(search="groupsearch"))

    assert [person.name for person in by_name.items[0].people] == ["Jane Doe"]
    assert {person.name for person in by_domain.items[0].people} == {"Jane Doe", "John Smith"}


async def test_by_company_pages_by_company_not_by_person(db_session):
    owner = await make_user(db_session, "grouppage@people.test")
    for index in range(3):
        company = await _make_company(db_session, owner, f"page-{index}.com")
        await _seed(db_session, owner, company, JANE, JOHN)

    second = await _by_company(db_session, owner, page=2, page_size=2)

    assert second.total == 3
    assert [group.company_domain for group in second.items] == ["page-2.com"]
    assert len(second.items[0].people) == 2


async def test_by_company_never_surfaces_another_users_people(db_session):
    owner = await make_user(db_session, "groupowner@people.test")
    other = await make_user(db_session, "groupother@people.test")
    company = await _make_company(db_session, owner, "groupowner.com")
    await _seed(db_session, owner, company, JANE)

    grouped = await _by_company(db_session, other)

    assert grouped.total == 0
    assert grouped.items == []
