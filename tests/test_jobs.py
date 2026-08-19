"""Tests for the shared job board, against the real test database (see
conftest.py's db_session fixture), each test in its own rolled-back
transaction.

The two things worth proving: upsert_jobs dedupes on (domain, title) instead
of duplicating, and saving a research result persists jobs alongside the
company row so the board is populated as a side effect of research, not a
separate step.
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
