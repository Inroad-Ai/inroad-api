"""Tests for the research save path on the app's own Postgres, against the
real test database (see conftest.py's db_session fixture), each test in its
own rolled-back transaction.

The three things worth proving: saving writes both rows, saving the same
domain twice updates the one company and its latest run rather than
duplicating, and neither the company nor its run is reachable by anyone
but their owner.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from app.core.errors import AppError
from app.db import research_run as research_run_db
from app.models.company import Company
from app.models.research_run import ResearchRun
from app.schemas.company import CompanyOut, CompanyStage
from app.schemas.dossier import (
    CompanyDossier,
    CompanyProfile,
    HiringResult,
    HomepageResult,
    PeopleResult,
    Person,
    PersonRole,
)
from app.schemas.people import PersonStage
from app.services import companies as companies_service
from app.services import people_records as people_records_service
from tests.helpers import make_user


def _dossier(domain: str = "acme.com", **overrides) -> CompanyDossier:
    values = {
        "domain": domain,
        "homepage": HomepageResult(
            url=f"https://{domain}",
            final_url=f"https://{domain}",
            status_code=200,
            title="Acme",
            description="We make things.",
        ),
        "hiring": HiringResult(
            is_hiring=True,
            open_roles=3,
            source="greenhouse",
            careers_url=f"https://{domain}/careers",
            sample_roles=["Backend Engineer"],
        ),
        "partial": False,
        "from_cache": False,
        "elapsed_ms": 120,
    }
    values.update(overrides)
    return CompanyDossier(**values)


async def _backdate_runs(db_session, company_id: uuid.UUID) -> None:
    """created_at defaults to now(), which is transaction start time, and this
    whole test file runs inside one transaction - so two saves that are
    separate requests in production land on the same timestamp here and
    "newest first" has nothing to sort on. Push the existing rows back so the
    ordering under test is the real one."""
    await db_session.execute(
        update(ResearchRun)
        .where(ResearchRun.company_id == company_id)
        .values(created_at=datetime.now(UTC) - timedelta(hours=1))
    )


async def test_research_history_shows_latest_run_per_company_and_paginates(db_session):
    owner = await make_user(db_session, "history-owner@runs.test")
    other = await make_user(db_session, "history-other@runs.test")
    now = datetime.now(UTC)

    async def add_run(user_id, domain, minutes_ago, partial=False):
        company = Company(user_id=user_id, domain=domain)
        db_session.add(company)
        await db_session.flush()
        run = ResearchRun(
            user_id=user_id,
            company_id=company.id,
            raw_response={},
            partial=partial,
            from_cache=False,
            elapsed_ms=100,
            created_at=now - timedelta(minutes=minutes_ago),
        )
        db_session.add(run)
        await db_session.flush()
        return company, run

    stripe, old_stripe = await add_run(owner, "stripe.com", 30)
    newest_stripe = await research_run_db.upsert_research_run(
        db_session,
        user_id=owner,
        company_id=stripe.id,
        raw_response={},
        partial=True,
        from_cache=False,
        elapsed_ms=120,
    )
    await add_run(owner, "cal.com", 10)
    await add_run(owner, "github.com", 20)
    await add_run(other, "private.com", 0)
    await db_session.flush()

    first = await companies_service.list_research_history(
        db_session, user_id=owner, offset=0, limit=2
    )
    second = await companies_service.list_research_history(
        db_session, user_id=owner, offset=2, limit=2
    )

    assert first.total == second.total == 3
    assert [item.domain for item in first.items] == ["stripe.com", "cal.com"]
    assert first.items[0].id == newest_stripe.id
    assert first.items[0].partial is True
    assert [item.domain for item in second.items] == ["github.com"]
    assert old_stripe.id == first.items[0].id


async def test_research_history_search_filters_before_pagination(db_session):
    owner = await make_user(db_session, "search-owner@runs.test")
    other = await make_user(db_session, "search-other@runs.test")
    for domain in ("stripe.com", "stripey.io", "a_b.com", "axb.com"):
        await companies_service.save_research_result(
            db_session, user_id=owner, dossier=_dossier(domain)
        )
    await companies_service.save_research_result(
        db_session, user_id=other, dossier=_dossier("stripe-private.com")
    )

    first = await companies_service.list_research_history(
        db_session, user_id=owner, search="STRIPE", offset=0, limit=1
    )
    second = await companies_service.list_research_history(
        db_session, user_id=owner, search="STRIPE", offset=1, limit=1
    )
    literal_underscore = await companies_service.list_research_history(
        db_session, user_id=owner, search="_", offset=0, limit=20
    )
    blank = await companies_service.list_research_history(
        db_session, user_id=owner, search="   ", offset=0, limit=20
    )

    assert first.total == second.total == 2
    assert [item.domain for item in first.items + second.items] == [
        "stripey.io",
        "stripe.com",
    ]
    assert literal_underscore.total == 1
    assert [item.domain for item in literal_underscore.items] == ["a_b.com"]
    assert blank.total == 4


async def test_save_creates_a_company_and_a_research_run(db_session):
    owner = await make_user(db_session, "save@runs.test")

    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier()
    )

    assert company.domain == "acme.com"
    assert company.user_id == owner
    assert company.homepage_title == "Acme"
    assert company.open_roles == 3
    assert company.hiring_source == "greenhouse"
    assert company.sample_roles == ["Backend Engineer"]
    # A brand new company starts in the first pipeline stage, not contacted.
    assert company.stage == CompanyStage.researched.value

    detail = await companies_service.get_company_detail(
        db_session, user_id=owner, company_id=company.id
    )
    assert detail.research_run_count == 1
    assert len(detail.recent_research_runs) == 1
    assert detail.recent_research_runs[0].elapsed_ms == 120
    assert detail.recent_research_runs[0].partial is False
    # The whole dossier round-trips, errors map included, not just the fields
    # copied onto the company row.
    assert detail.latest_research is not None
    assert detail.latest_research.domain == "acme.com"
    assert detail.latest_research.news is None


async def test_detail_carries_the_synthesized_profile_through_to_the_company_out_field(
    db_session,
):
    """Regression test: get_company_detail used to rebuild CompanyDetail from
    CompanyOut(...).model_dump(), which keys the dict by field name
    ("profile") - but that field reads via validation_alias="profile_json",
    so re-validating the dict through CompanyDetail(**...) silently dropped
    it back to None. Caught by hand against a real saved dossier before this
    test existed."""
    owner = await make_user(db_session, "profile-roundtrip@runs.test")
    profile = CompanyProfile(
        what_it_does="Builds rockets.",
        tech_stack=["Python"],
    )

    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(profile=profile)
    )

    assert company.profile_json is not None

    detail = await companies_service.get_company_detail(
        db_session, user_id=owner, company_id=company.id
    )
    assert detail.profile is not None
    assert detail.profile.what_it_does == "Builds rockets."
    assert detail.profile.tech_stack == ["Python"]


async def test_save_persists_the_people_a_run_found(db_session):
    owner = await make_user(db_session, "people@runs.test")
    person = Person(
        name="Jane Doe", role_category=PersonRole.founder, title="CEO", source="team-page"
    )

    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(people=PeopleResult(people=[person]))
    )

    detail = await companies_service.get_company_detail(
        db_session, user_id=owner, company_id=company.id
    )
    assert [p.name for p in detail.people] == ["Jane Doe"]
    assert detail.people[0].role_category == PersonRole.founder
    assert detail.people[0].stage == "found"


async def test_re_researching_upserts_people_without_duplicating_or_resetting_stage(db_session):
    owner = await make_user(db_session, "people-reresearch@runs.test")
    person = Person(
        name="Jane Doe", role_category=PersonRole.founder, title="CEO", source="team-page"
    )

    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(people=PeopleResult(people=[person]))
    )
    detail = await companies_service.get_company_detail(
        db_session, user_id=owner, company_id=company.id
    )
    await people_records_service.update_person_stage(
        db_session,
        user_id=owner,
        person_id=detail.people[0].id,
        new_stage=PersonStage.contacted,
    )

    updated_person = person.model_copy(update={"title": "Co-CEO"})
    await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(people=PeopleResult(people=[updated_person]))
    )

    redetail = await companies_service.get_company_detail(
        db_session, user_id=owner, company_id=company.id
    )
    assert len(redetail.people) == 1
    assert redetail.people[0].title == "Co-CEO"
    assert redetail.people[0].stage == "contacted"


async def test_matched_role_fields_round_trip_through_company_out(db_session):
    """Regression test: set_matched_role wrote the three columns correctly
    from day one, but CompanyOut never declared them, so every API response
    silently showed null regardless of what was in Postgres. Caught by hand
    against a real company-match run before this test existed."""
    owner = await make_user(db_session, "matched-role@runs.test")
    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier()
    )

    updated = await companies_service.set_matched_role(
        db_session,
        user_id=owner,
        company_id=company.id,
        matched_role_title="Remote Backend Engineer",
        matched_role_url="https://acme.com/jobs/backend",
        matched_posted_text="2 days ago",
    )

    out = CompanyOut.model_validate(updated)
    assert out.matched_role_title == "Remote Backend Engineer"
    assert out.matched_role_url == "https://acme.com/jobs/backend"
    assert out.matched_posted_text == "2 days ago"


async def test_saving_the_same_domain_twice_updates_one_company_and_one_run(db_session):
    owner = await make_user(db_session, "resave@runs.test")

    first = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier()
    )
    await _backdate_runs(db_session, first.id)
    second = await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(
            hiring=HiringResult(is_hiring=True, open_roles=7, source="lever"),
            elapsed_ms=350,
        ),
    )

    assert second.id == first.id
    assert second.open_roles == 7
    assert second.hiring_source == "lever"

    listed = await companies_service.list_companies(
        db_session,
        user_id=owner,
        search=None,
        stage=None,
        sort=companies_service.CompanySort.domain_asc,
        page=1,
        page_size=25,
    )
    assert listed.total == 1

    detail = await companies_service.get_company_detail(
        db_session, user_id=owner, company_id=first.id
    )
    assert detail.research_run_count == 1
    assert detail.recent_research_runs[0].elapsed_ms == 350
    assert detail.latest_research is not None
    assert detail.latest_research.hiring is not None
    assert detail.latest_research.hiring.open_roles == 7


async def test_re_researching_does_not_reset_pipeline_state(db_session):
    owner = await make_user(db_session, "pipeline@runs.test")
    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier("stripe.com")
    )
    await companies_service.update_stage(
        db_session, user_id=owner, company_id=company.id, new_stage=CompanyStage.contacted
    )
    await companies_service.update_notes(
        db_session, user_id=owner, company_id=company.id, notes="Emailed their head of eng."
    )

    await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier("stripe.com")
    )

    reread = await companies_service.get_company(db_session, user_id=owner, company_id=company.id)
    assert reread.stage == CompanyStage.contacted.value
    assert reread.contacted_at is not None
    assert reread.notes == "Emailed their head of eng."


async def test_two_users_can_each_save_the_same_domain(db_session):
    """(user_id, domain) is unique, not domain alone: one user researching a
    company must not collide with another user who already has it."""
    owner = await make_user(db_session, "shared-a@runs.test")
    other = await make_user(db_session, "shared-b@runs.test")

    mine = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier("shared.com")
    )
    theirs = await companies_service.save_research_result(
        db_session, user_id=other, dossier=_dossier("shared.com")
    )

    assert mine.id != theirs.id


async def test_research_history_is_scoped_to_the_owner(db_session):
    owner = await make_user(db_session, "owner@runs.test")
    other = await make_user(db_session, "other@runs.test")
    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier("private.com")
    )

    with pytest.raises(AppError) as exc_info:
        await companies_service.get_company_detail(db_session, user_id=other, company_id=company.id)

    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "company_not_found"


async def test_another_users_run_is_not_reachable_through_your_own_company(db_session):
    """The run's own user_id is filtered too, not just the company's. A row
    mislabelled at write time must not leak through a company the caller does
    own."""
    owner = await make_user(db_session, "leak-owner@runs.test")
    other = await make_user(db_session, "leak-other@runs.test")

    company = Company(user_id=owner, domain="crossed.com")
    db_session.add(company)
    await db_session.flush()

    await research_run_db.upsert_research_run(
        db_session,
        user_id=other,
        company_id=company.id,
        raw_response=_dossier("crossed.com").model_dump(mode="json"),
        partial=False,
        from_cache=False,
        elapsed_ms=99,
    )

    detail = await companies_service.get_company_detail(
        db_session, user_id=owner, company_id=company.id
    )

    assert detail.research_run_count == 0
    assert detail.recent_research_runs == []
    assert detail.latest_research is None
    for user_id in (owner, other):
        history = await companies_service.list_research_history(
            db_session, user_id=user_id, offset=0, limit=20
        )
        assert history.total == 0
        assert history.items == []


async def test_detail_for_a_company_with_no_runs_reports_an_empty_history(db_session):
    owner = await make_user(db_session, "norun@runs.test")
    company = Company(user_id=owner, domain="unresearched.com")
    db_session.add(company)
    await db_session.flush()

    detail = await companies_service.get_company_detail(
        db_session, user_id=owner, company_id=company.id
    )

    assert detail.research_run_count == 0
    assert detail.latest_research is None


async def test_retries_keep_only_the_latest_run(db_session):
    owner = await make_user(db_session, "capped@runs.test")
    company = None
    for _ in range(7):
        company = await companies_service.save_research_result(
            db_session, user_id=owner, dossier=_dossier("busy.com")
        )

    detail = await companies_service.get_company_detail(
        db_session, user_id=owner, company_id=company.id
    )

    assert detail.research_run_count == 1
    assert len(detail.recent_research_runs) == 1


async def test_a_partial_dossier_is_saved_with_its_errors(db_session):
    """A dead site is a partial dossier, not a failure: it still saves, and the
    reasons stay in raw_response for debugging."""
    owner = await make_user(db_session, "partial@runs.test")

    company = await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(
            "broken.com",
            hiring=None,
            errors={"hiring": "timed out after 8s"},
            partial=True,
        ),
    )

    # None means "could not determine" and must not become 0 on the way in.
    assert company.is_hiring is None
    assert company.open_roles is None
    assert company.sample_roles == []

    detail = await companies_service.get_company_detail(
        db_session, user_id=owner, company_id=company.id
    )
    assert detail.recent_research_runs[0].partial is True
    assert detail.latest_research is not None
    assert detail.latest_research.errors == {"hiring": "timed out after 8s"}
