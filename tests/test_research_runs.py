"""Tests for the research save path on the app's own Postgres, against the
real test database (see conftest.py's db_session fixture), each test in its
own rolled-back transaction.

The three things worth proving: saving writes both rows, saving the same
domain twice updates the one company and appends a second run rather than
duplicating, and neither the company nor its runs are reachable by anyone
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
from tests.goal_helpers import goal_id_for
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


async def test_save_creates_a_company_and_a_research_run(db_session):
    owner = await make_user(db_session, "save@runs.test")

    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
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
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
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
        db_session,
        user_id=owner,
        dossier=_dossier(profile=profile),
        goal_id=await goal_id_for(db_session, owner),
    )

    assert company.profile_json is not None

    detail = await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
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
        db_session,
        user_id=owner,
        dossier=_dossier(people=PeopleResult(people=[person])),
        goal_id=await goal_id_for(db_session, owner),
    )

    detail = await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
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
        db_session,
        user_id=owner,
        dossier=_dossier(people=PeopleResult(people=[person])),
        goal_id=await goal_id_for(db_session, owner),
    )
    detail = await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    await people_records_service.update_person_stage(
        db_session,
        user_id=owner,
        person_id=detail.people[0].id,
        new_stage=PersonStage.contacted,
        goal_id=await goal_id_for(db_session, owner),
    )

    updated_person = person.model_copy(update={"title": "Co-CEO"})
    await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(people=PeopleResult(people=[updated_person])),
        goal_id=await goal_id_for(db_session, owner),
    )

    redetail = await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert len(redetail.people) == 1
    assert redetail.people[0].title == "Co-CEO"
    assert redetail.people[0].stage == "contacted"


async def test_a_matched_company_is_saved_before_research_and_research_fills_it(db_session):
    """The match pipeline saves a company the moment it is found; research
    lands on the same row later and keeps the matched role. CompanyOut must
    declare the matched_role_* fields (they once silently read as null)."""
    owner = await make_user(db_session, "matched-role@runs.test")
    saved = await companies_service.save_matched_company(
        db_session,
        user_id=owner,
        domain=_dossier().domain,
        matched_role_title="Remote Backend Engineer",
        matched_role_url="https://acme.com/jobs/backend",
        matched_posted_text="2026-10-30",
        goal_id=await goal_id_for(db_session, owner),
    )
    assert CompanyOut.model_validate(saved).homepage_title is None

    researched = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )
    assert researched.id == saved.id
    out = CompanyOut.model_validate(researched)
    assert out.matched_role_title == "Remote Backend Engineer"
    assert out.matched_role_url == "https://acme.com/jobs/backend"
    assert out.matched_posted_text == "2026-10-30"


async def test_saving_the_same_domain_twice_updates_one_company_and_adds_a_run(db_session):
    owner = await make_user(db_session, "resave@runs.test")

    first = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=_dossier(), goal_id=await goal_id_for(db_session, owner)
    )
    await _backdate_runs(db_session, first.id)
    second = await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(
            hiring=HiringResult(is_hiring=True, open_roles=7, source="lever"),
            elapsed_ms=350,
        ),
        goal_id=await goal_id_for(db_session, owner),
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
        goal_id=await goal_id_for(db_session, owner),
    )
    assert listed.total == 1

    detail = await companies_service.get_company_detail(
        db_session, user_id=owner, company_id=first.id, goal_id=await goal_id_for(db_session, owner)
    )
    assert detail.research_run_count == 2
    # Newest first, so the second run's timing is what the page shows on top.
    assert detail.recent_research_runs[0].elapsed_ms == 350
    assert detail.latest_research is not None
    assert detail.latest_research.hiring is not None
    assert detail.latest_research.hiring.open_roles == 7


async def test_re_researching_does_not_reset_pipeline_state(db_session):
    owner = await make_user(db_session, "pipeline@runs.test")
    company = await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier("stripe.com"),
        goal_id=await goal_id_for(db_session, owner),
    )
    await companies_service.update_stage(
        db_session,
        user_id=owner,
        company_id=company.id,
        new_stage=CompanyStage.contacted,
        goal_id=await goal_id_for(db_session, owner),
    )
    await companies_service.update_notes(
        db_session,
        user_id=owner,
        company_id=company.id,
        notes="Emailed their head of eng.",
        goal_id=await goal_id_for(db_session, owner),
    )

    await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier("stripe.com"),
        goal_id=await goal_id_for(db_session, owner),
    )

    reread = await companies_service.get_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert reread.stage == CompanyStage.contacted.value
    assert reread.contacted_at is not None
    assert reread.notes == "Emailed their head of eng."


async def test_two_users_can_each_save_the_same_domain(db_session):
    """(user_id, domain) is unique, not domain alone: one user researching a
    company must not collide with another user who already has it."""
    owner = await make_user(db_session, "shared-a@runs.test")
    other = await make_user(db_session, "shared-b@runs.test")

    mine = await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier("shared.com"),
        goal_id=await goal_id_for(db_session, owner),
    )
    theirs = await companies_service.save_research_result(
        db_session,
        user_id=other,
        dossier=_dossier("shared.com"),
        goal_id=await goal_id_for(db_session, other),
    )

    assert mine.id != theirs.id


async def test_research_history_is_scoped_to_the_owner(db_session):
    owner = await make_user(db_session, "owner@runs.test")
    other = await make_user(db_session, "other@runs.test")
    company = await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier("private.com"),
        goal_id=await goal_id_for(db_session, owner),
    )

    with pytest.raises(AppError) as exc_info:
        await companies_service.get_company_detail(
            db_session,
            user_id=other,
            company_id=company.id,
            goal_id=await goal_id_for(db_session, other),
        )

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

    await research_run_db.insert_research_run(
        db_session,
        user_id=other,
        company_id=company.id,
        raw_response=_dossier("crossed.com").model_dump(mode="json"),
        partial=False,
        from_cache=False,
        elapsed_ms=99,
        goal_id=await goal_id_for(db_session, other),
    )

    detail = await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert detail.research_run_count == 0
    assert detail.recent_research_runs == []
    assert detail.latest_research is None


async def test_detail_for_a_company_with_no_runs_reports_an_empty_history(db_session):
    owner = await make_user(db_session, "norun@runs.test")
    company = Company(user_id=owner, domain="unresearched.com")
    db_session.add(company)
    await db_session.flush()

    detail = await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert detail.research_run_count == 0
    assert detail.latest_research is None


async def test_recent_runs_are_capped_but_the_count_is_not(db_session):
    owner = await make_user(db_session, "capped@runs.test")
    company = None
    for _ in range(companies_service.RECENT_RESEARCH_RUNS_LIMIT + 2):
        company = await companies_service.save_research_result(
            db_session,
            user_id=owner,
            dossier=_dossier("busy.com"),
            goal_id=await goal_id_for(db_session, owner),
        )

    detail = await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert detail.research_run_count == companies_service.RECENT_RESEARCH_RUNS_LIMIT + 2
    assert len(detail.recent_research_runs) == companies_service.RECENT_RESEARCH_RUNS_LIMIT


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
        goal_id=await goal_id_for(db_session, owner),
    )

    # None means "could not determine" and must not become 0 on the way in.
    assert company.is_hiring is None
    assert company.open_roles is None
    assert company.sample_roles == []

    detail = await companies_service.get_company_detail(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert detail.recent_research_runs[0].partial is True
    assert detail.latest_research is not None
    assert detail.latest_research.errors == {"hiring": "timed out after 8s"}
