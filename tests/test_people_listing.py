"""Tests for the contacts board's server-side listing: search, filters, sort,
paging, the summary counts and the by-company grouping - against the real
Postgres test database (see conftest.py's db_session fixture).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.db import people as people_db
from app.schemas.dossier import Person, PersonRole
from app.schemas.people import PersonFilters, PersonSort, PersonStage
from app.services import people_records as people_records_service
from tests.helpers import make_user

JANE = Person(name="Jane Doe", role_category=PersonRole.founder, title="CEO", source="team-page")
JOHN = Person(name="John Smith", role_category=PersonRole.recruiter, source="team-page")


async def _make_company(db_session, user_id, domain="acme.com", **overrides):
    from app.models.company import Company

    company = Company(user_id=user_id, domain=domain, **overrides)
    db_session.add(company)
    await db_session.flush()
    return company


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
