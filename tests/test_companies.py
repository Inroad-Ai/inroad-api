"""Tests for the company service and its db layer, against the real Postgres
test database (see conftest.py's db_session fixture), each test in its own
rolled-back transaction. Same reasoning as test_profile.py: this stack talks
to Postgres directly through SQLAlchemy, so there's no HTTP boundary to mock.

Companies are inserted directly here rather than through a service call:
creation goes through the research writer, which test_research_runs.py
covers.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.core.errors import AppError
from app.models.company import Company
from app.schemas.company import CompanySort, CompanyStage
from app.schemas.dossier import CompanyDossier, HiringResult, HomepageResult
from app.services import companies as companies_service
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user


async def _make_company(db_session, user_id: uuid.UUID, domain: str, **overrides) -> Company:
    company = Company(user_id=user_id, domain=domain, **overrides)
    db_session.add(company)
    await db_session.flush()
    return company


async def test_list_returns_only_the_callers_companies(db_session):
    owner = await make_user(db_session, "owner@companies.test")
    other = await make_user(db_session, "other@companies.test")
    await _make_company(db_session, owner, "mine.com")
    await _make_company(db_session, other, "theirs.com")

    listed = await companies_service.list_companies(
        db_session,
        user_id=owner,
        search=None,
        stage=None,
        sort=CompanySort.updated_desc,
        page=1,
        page_size=25,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert listed.total == 1
    assert [item.domain for item in listed.items] == ["mine.com"]


async def test_list_filters_by_stage_and_domain_search(db_session):
    owner = await make_user(db_session, "filters@companies.test")
    await _make_company(db_session, owner, "stripe.com", stage="contacted")
    await _make_company(db_session, owner, "stripey.io", stage="researched")
    await _make_company(db_session, owner, "acme.com", stage="contacted")

    by_stage = await companies_service.list_companies(
        db_session,
        user_id=owner,
        search=None,
        stage=CompanyStage.contacted.value,
        sort=CompanySort.domain_asc,
        page=1,
        page_size=25,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert [item.domain for item in by_stage.items] == ["acme.com", "stripe.com"]

    by_search = await companies_service.list_companies(
        db_session,
        user_id=owner,
        search="stripe",
        stage=None,
        sort=CompanySort.domain_asc,
        page=1,
        page_size=25,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert [item.domain for item in by_search.items] == ["stripe.com", "stripey.io"]


async def test_search_treats_like_wildcards_literally(db_session):
    owner = await make_user(db_session, "wildcards@companies.test")
    await _make_company(db_session, owner, "a_b.com")
    await _make_company(db_session, owner, "axb.com")

    listed = await companies_service.list_companies(
        db_session,
        user_id=owner,
        search="a_b",
        stage=None,
        sort=CompanySort.domain_asc,
        page=1,
        page_size=25,
        goal_id=await goal_id_for(db_session, owner),
    )

    # Unescaped, "_" is LIKE's any-character wildcard and axb.com matches too.
    assert [item.domain for item in listed.items] == ["a_b.com"]


async def test_list_paginates_with_a_total_for_the_whole_set(db_session):
    owner = await make_user(db_session, "pages@companies.test")
    for index in range(3):
        await _make_company(db_session, owner, f"company{index}.com")

    page_two = await companies_service.list_companies(
        db_session,
        user_id=owner,
        search=None,
        stage=None,
        sort=CompanySort.domain_asc,
        page=2,
        page_size=2,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert page_two.total == 3
    assert [item.domain for item in page_two.items] == ["company2.com"]


async def test_get_by_id_returns_the_callers_company(db_session):
    owner = await make_user(db_session, "getter@companies.test")
    company = await _make_company(db_session, owner, "readable.com")

    found = await companies_service.get_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert found.id == company.id
    assert found.domain == "readable.com"


async def test_get_by_id_404s_for_another_users_company(db_session):
    owner = await make_user(db_session, "owner2@companies.test")
    other = await make_user(db_session, "other2@companies.test")
    company = await _make_company(db_session, owner, "private.com")

    with pytest.raises(AppError) as exc_info:
        await companies_service.get_company(
            db_session,
            user_id=other,
            company_id=company.id,
            goal_id=await goal_id_for(db_session, other),
        )

    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "company_not_found"


async def test_get_by_id_404s_for_an_unknown_id(db_session):
    owner = await make_user(db_session, "missing@companies.test")

    with pytest.raises(AppError) as exc_info:
        await companies_service.get_company(
            db_session,
            user_id=owner,
            company_id=uuid.uuid4(),
            goal_id=await goal_id_for(db_session, owner),
        )

    # Same code and status as someone else's company, so the two are
    # indistinguishable from outside.
    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "company_not_found"


async def test_update_notes_persists(db_session):
    owner = await make_user(db_session, "notes@companies.test")
    company = await _make_company(db_session, owner, "noted.com")

    await companies_service.update_notes(
        db_session,
        user_id=owner,
        company_id=company.id,
        notes="Spoke to their head of eng.",
        goal_id=await goal_id_for(db_session, owner),
    )

    reread = await companies_service.get_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert reread.notes == "Spoke to their head of eng."


async def test_update_notes_404s_for_another_users_company(db_session):
    owner = await make_user(db_session, "owner3@companies.test")
    other = await make_user(db_session, "other3@companies.test")
    company = await _make_company(db_session, owner, "notmine.com", notes="original")

    with pytest.raises(AppError) as exc_info:
        await companies_service.update_notes(
            db_session,
            user_id=other,
            company_id=company.id,
            notes="overwritten",
            goal_id=await goal_id_for(db_session, other),
        )
    assert exc_info.value.status_code == 404

    reread = await companies_service.get_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert reread.notes == "original"


async def test_update_stage_persists(db_session):
    owner = await make_user(db_session, "stage@companies.test")
    company = await _make_company(db_session, owner, "moving.com")

    updated = await companies_service.update_stage(
        db_session,
        user_id=owner,
        company_id=company.id,
        new_stage=CompanyStage.interviewing,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert updated.stage == "interviewing"
    reread = await companies_service.get_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert reread.stage == "interviewing"


async def test_update_stage_404s_for_another_users_company(db_session):
    owner = await make_user(db_session, "owner4@companies.test")
    other = await make_user(db_session, "other4@companies.test")
    company = await _make_company(db_session, owner, "hands-off.com")

    with pytest.raises(AppError) as exc_info:
        await companies_service.update_stage(
            db_session,
            user_id=other,
            company_id=company.id,
            new_stage=CompanyStage.closed,
            goal_id=await goal_id_for(db_session, other),
        )
    assert exc_info.value.status_code == 404

    reread = await companies_service.get_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert reread.stage == "researched"


async def test_first_move_to_contacted_stamps_contacted_at(db_session):
    owner = await make_user(db_session, "stamp@companies.test")
    company = await _make_company(db_session, owner, "reached.com")
    assert company.contacted_at is None

    updated = await companies_service.update_stage(
        db_session,
        user_id=owner,
        company_id=company.id,
        new_stage=CompanyStage.contacted,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert updated.contacted_at is not None


async def test_contacted_at_is_never_overwritten_on_re_entry(db_session):
    owner = await make_user(db_session, "restamp@companies.test")
    original = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    company = await _make_company(
        db_session, owner, "returning.com", stage="responded", contacted_at=original
    )

    await companies_service.update_stage(
        db_session,
        user_id=owner,
        company_id=company.id,
        new_stage=CompanyStage.contacted,
        goal_id=await goal_id_for(db_session, owner),
    )

    reread = await companies_service.get_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert reread.contacted_at == original


async def test_other_stages_never_stamp_contacted_at(db_session):
    owner = await make_user(db_session, "nostamp@companies.test")
    company = await _make_company(db_session, owner, "skipped.com")

    await companies_service.update_stage(
        db_session,
        user_id=owner,
        company_id=company.id,
        new_stage=CompanyStage.rejected,
        goal_id=await goal_id_for(db_session, owner),
    )

    reread = await companies_service.get_company(
        db_session,
        user_id=owner,
        company_id=company.id,
        goal_id=await goal_id_for(db_session, owner),
    )
    assert reread.contacted_at is None


async def test_overview_stats_count_only_the_callers_companies(db_session):
    owner = await make_user(db_session, "overview@companies.test")
    other = await make_user(db_session, "overview-other@companies.test")
    now = datetime.now(UTC)

    await _make_company(db_session, owner, "recent.com", stage="contacted", contacted_at=now)
    await _make_company(
        db_session,
        owner,
        "older.com",
        stage="contacted",
        contacted_at=now - timedelta(days=20),
    )
    await _make_company(db_session, owner, "fresh.com", stage="researched")
    await _make_company(
        db_session, other, "somebody-elses.com", stage="contacted", contacted_at=now
    )

    stats = await companies_service.get_overview_stats(
        db_session,
        user_id=owner,
        contacted_window_days=14,
        goal_id=await goal_id_for(db_session, owner),
    )

    assert stats.total_companies == 3
    assert stats.by_stage["contacted"] == 2
    assert stats.by_stage["researched"] == 1
    assert stats.contacted_within_window == 1
    assert stats.contacted_within_prior_window == 1
    assert len(stats.companies_by_week) == companies_service.WEEKLY_TREND_WEEKS
    assert sum(point.count for point in stats.companies_by_week) == 3


async def test_a_company_with_no_site_title_is_named_after_its_job_board(db_session):
    owner = await make_user(db_session, "named@companies.test")
    dossier = CompanyDossier(
        domain="sumup.com", hiring=HiringResult(is_hiring=True, company_name="SumUp")
    )

    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=dossier, goal_id=await goal_id_for(db_session, owner)
    )

    assert company.homepage_title == "SumUp"


async def test_the_site_title_wins_over_the_job_boards_name(db_session):
    owner = await make_user(db_session, "titled@companies.test")
    dossier = CompanyDossier(
        domain="acme.com",
        homepage=HomepageResult(
            url="https://acme.com/",
            final_url="https://acme.com/",
            status_code=200,
            title="Acme | Payments",
        ),
        hiring=HiringResult(is_hiring=True, company_name="Acme Inc board"),
    )

    company = await companies_service.save_research_result(
        db_session, user_id=owner, dossier=dossier, goal_id=await goal_id_for(db_session, owner)
    )

    assert company.homepage_title == "Acme | Payments"
