"""Tests for the shared job board, against the real test database (see
conftest.py's db_session fixture), each test in its own rolled-back
transaction.

The two things worth proving: upsert_jobs dedupes on (domain,
external_id) instead of duplicating, and saving a research result persists
jobs alongside the company row so the board is populated as a side effect of
research, not a separate step.
"""

from __future__ import annotations

from sqlalchemy import select

from app.db import jobs as jobs_db
from app.models.job import Job
from app.schemas.dossier import HiringResult, RolePosting
from app.services import companies as companies_service
from app.services import jobs as jobs_service
from tests.helpers import make_user
from tests.test_research_runs import _dossier


async def test_upsert_jobs_dedupes_on_domain_and_title(db_session):
    await jobs_db.upsert_jobs(
        db_session,
        domain="acme.com",
        company_name="Acme",
        source="greenhouse",
        postings=[RolePosting(title="Backend Engineer", url="https://acme.com/jobs/1")],
    )
    await jobs_db.upsert_jobs(
        db_session,
        domain="acme.com",
        company_name="Acme Inc",
        source="greenhouse",
        postings=[RolePosting(title="Backend Engineer", url="https://acme.com/jobs/1-updated")],
    )

    rows = (await db_session.execute(select(Job).where(Job.domain == "acme.com"))).scalars().all()
    assert len(rows) == 1
    assert rows[0].company_name == "Acme Inc"
    assert rows[0].url == "https://acme.com/jobs/1-updated"


async def test_upsert_jobs_keeps_distinct_titles_separate(db_session):
    await jobs_db.upsert_jobs(
        db_session,
        domain="acme.com",
        company_name="Acme",
        source="lever",
        postings=[
            RolePosting(title="Backend Engineer"),
            RolePosting(title="Frontend Engineer"),
        ],
    )

    rows = (await db_session.execute(select(Job).where(Job.domain == "acme.com"))).scalars().all()
    assert {row.title for row in rows} == {"Backend Engineer", "Frontend Engineer"}


async def test_saving_research_result_persists_its_jobs(db_session):
    owner = await make_user(db_session, "jobs@research.test")

    await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(
            domain="jobsco.com",
            hiring=HiringResult(
                is_hiring=True,
                open_roles=1,
                source="ashby",
                careers_url="https://jobsco.com/careers",
                sample_roles=["Product Designer"],
                role_postings=[
                    RolePosting(title="Product Designer", url="https://jobsco.com/roles/1")
                ],
            ),
        ),
    )

    board = await jobs_service.list_jobs(db_session, search=None, page=1, page_size=25)
    titles = [item.title for item in board.items]
    assert "Product Designer" in titles


async def test_two_users_researching_the_same_company_do_not_duplicate_the_job(db_session):
    """The board is a shared pool: two different users surfacing the same
    posting must not produce two cards."""
    first_user = await make_user(db_session, "one@shared-jobs.test")
    second_user = await make_user(db_session, "two@shared-jobs.test")
    hiring = HiringResult(
        is_hiring=True,
        open_roles=1,
        source="lever",
        role_postings=[RolePosting(title="Data Scientist", url="https://shared.com/jobs/1")],
    )

    await companies_service.save_research_result(
        db_session, user_id=first_user, dossier=_dossier(domain="shared.com", hiring=hiring)
    )
    await companies_service.save_research_result(
        db_session, user_id=second_user, dossier=_dossier(domain="shared.com", hiring=hiring)
    )

    board = await jobs_service.list_jobs(db_session, search=None, page=1, page_size=25)
    matches = [item for item in board.items if item.title == "Data Scientist"]
    assert len(matches) == 1


async def test_careers_page_roles_fall_back_to_the_careers_url(db_session):
    """careers-page extraction yields titles with no per-role link. Without a
    url the board has nothing to apply to and hides the row."""
    owner = await make_user(db_session, "careers@jobs.test")

    await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(
            domain="pangolin.test",
            hiring=HiringResult(
                is_hiring=True,
                open_roles=2,
                source="careers-page",
                careers_url="https://pangolin.test/careers",
                sample_roles=["Founding Engineer", "Sales and Growth"],
                role_postings=[
                    RolePosting(title="Founding Engineer"),
                    RolePosting(title="Sales and Growth"),
                ],
            ),
        ),
    )

    rows = (
        (await db_session.execute(select(Job).where(Job.domain == "pangolin.test")))
        .scalars()
        .all()
    )
    assert len(rows) == 2
    assert {row.url for row in rows} == {"https://pangolin.test/careers"}


async def test_a_posting_with_its_own_url_keeps_it(db_session):
    owner = await make_user(db_session, "ats@jobs.test")

    await companies_service.save_research_result(
        db_session,
        user_id=owner,
        dossier=_dossier(
            domain="atsco.test",
            hiring=HiringResult(
                is_hiring=True,
                open_roles=1,
                source="greenhouse",
                careers_url="https://atsco.test/careers",
                role_postings=[
                    RolePosting(title="Backend Engineer", url="https://atsco.test/jobs/9")
                ],
            ),
        ),
    )

    row = (
        await db_session.execute(select(Job).where(Job.domain == "atsco.test"))
    ).scalar_one()
    assert row.url == "https://atsco.test/jobs/9"


async def test_same_title_in_two_locations_stays_two_rows(db_session):
    """One Greenhouse board lists the same title in several countries. Keyed
    on title alone they collapsed into one row and five roles vanished."""
    await jobs_db.upsert_jobs(
        db_session,
        domain="acme.com",
        company_name="Acme",
        source="greenhouse",
        postings=[
            RolePosting(title="Account Executive", external_id="1", location="Berlin, Germany"),
            RolePosting(title="Account Executive", external_id="2", location="Remote, Italy"),
        ],
    )

    rows = (await db_session.execute(select(Job).where(Job.domain == "acme.com"))).scalars().all()
    assert len(rows) == 2
    assert sorted(r.location for r in rows) == ["Berlin, Germany", "Remote, Italy"]


async def test_upsert_persists_the_role_detail(db_session):
    from datetime import datetime, timezone

    posted = datetime(2026, 8, 17, tzinfo=timezone.utc)
    await jobs_db.upsert_jobs(
        db_session,
        domain="acme.com",
        company_name="Acme",
        source="ashby",
        postings=[
            RolePosting(
                title="Backend Engineer",
                external_id="abc",
                location="Remote (EMEA)",
                remote=True,
                department="Engineering",
                employment_type="FullTime",
                posted_at=posted,
            )
        ],
    )

    row = (await db_session.execute(select(Job))).scalars().one()
    assert row.external_id == "abc"
    assert row.location == "Remote (EMEA)"
    assert row.remote is True
    assert row.department == "Engineering"
    assert row.employment_type == "FullTime"
    assert row.posted_at == posted
    assert row.apply_url_state == "unverified"
    assert row.closed_at is None


async def test_a_posting_without_its_own_id_falls_back_to_a_stable_hash(db_session):
    """A careers page publishes no ids, so the title is the identity. Two
    runs over the same page must not stack up duplicate rows."""
    for _ in range(2):
        await jobs_db.upsert_jobs(
            db_session,
            domain="acme.com",
            company_name="Acme",
            source="careers-page",
            postings=[RolePosting(title="Backend Engineer")],
        )

    rows = (await db_session.execute(select(Job))).scalars().all()
    assert len(rows) == 1
    assert rows[0].external_id
