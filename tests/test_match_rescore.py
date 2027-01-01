"""One saved score per job, and the list filters that read what is saved with it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.db import companies as companies_db
from app.pipelines.state import MatchCandidate, ProfileSnapshot
from app.schemas.company import CompanySort
from app.schemas.dossier import CompanyDossier, HiringResult, RolePosting
from app.schemas.job_match import JobFacts
from app.services import companies as companies_service
from app.services import match_rescore
from app.services.preference_fit import NO_RULES
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

PROFILE = ProfileSnapshot(
    target_roles=["Backend Engineer"],
    work_preference=["Remote"],
    location="Lahore, Pakistan",
    skills=["Python", "PostgreSQL"],
)
TODAY = datetime.now(UTC).date()


def _posting(title="Backend Engineer", url="https://acme.example/1", **values) -> RolePosting:
    return RolePosting(
        title=title,
        url=url,
        location="Remote - Worldwide",
        workplace_type="remote",
        **values,
    )


@pytest.fixture
async def saved(db_session, monkeypatch):
    async def snapshot(db, *, user_id):
        return PROFILE

    monkeypatch.setattr(match_rescore, "find_snapshot", snapshot)
    user = await make_user(db_session, "rescore@example.com")
    goal = await goal_id_for(db_session, user)

    async def save(domain, *, score=50, days=1, title="Backend Engineer", facts=None):
        return await companies_service.save_candidate(
            db_session,
            user_id=user,
            goal_id=goal,
            candidate=MatchCandidate(
                domain=domain,
                matched_role_title=title,
                matched_role_url="https://acme.example/1",
                matched_posted_text=(TODAY - timedelta(days=days)).isoformat() if days else "new",
                fit_score=score,
                fit_reasons=["Hiring post on Hacker News", "Matches your target"],
                facts=facts or JobFacts(place="Berlin, Germany", workplace="hybrid"),
            ),
        )

    save.user, save.goal = user, goal
    return save


async def test_research_leaves_one_score_that_every_page_shows(db_session, saved):
    company = await saved("acme.com", score=12)
    dossier = CompanyDossier(
        domain="acme.com",
        hiring=HiringResult(is_hiring=True, role_postings=[_posting(skills=["Python", "Kafka"])]),
    )
    await companies_service.save_research_result(
        db_session, user_id=saved.user, goal_id=saved.goal, dossier=dossier
    )
    await db_session.refresh(company)

    assert company.fit_score != 12
    assert company.fit_reasons[0] == "Hiring post on Hacker News"
    assert company.match_facts["gap"] == "Asks for Kafka, which is not on your profile"
    detail = await companies_service.get_company_detail(
        db_session, user_id=saved.user, goal_id=saved.goal, company_id=company.id
    )
    for role in detail.fitting_roles:
        assert role.match.score == company.fit_score


async def test_a_job_that_was_not_read_keeps_its_score(saved):
    company = await saved("acme.com", score=61)
    assert match_rescore.rescored(company, [], PROFILE, NO_RULES) is None
    other = [_posting("Head of Sales", "https://acme.example/2")]
    assert match_rescore.rescored(company, other, PROFILE, NO_RULES) is None


async def test_the_whole_list_is_rescored_without_looking_newly_updated(db_session, saved):
    company = await saved("acme.com")
    await companies_service.save_research_result(
        db_session,
        user_id=saved.user,
        goal_id=saved.goal,
        dossier=CompanyDossier(
            domain="acme.com", hiring=HiringResult(is_hiring=True, role_postings=[_posting()])
        ),
    )
    await companies_db.set_match(
        db_session, user_id=saved.user, company_id=company.id, values={"fit_score": 1}
    )
    await db_session.refresh(company)
    before = company.updated_at

    changed = await match_rescore.rescore_goal(db_session, user_id=saved.user, goal_id=saved.goal)

    await db_session.refresh(company)
    assert changed == 1 and company.fit_score > 1 and company.updated_at == before
    again = await match_rescore.rescore_goal(db_session, user_id=saved.user, goal_id=saved.goal)
    assert again == 0


async def _domains(db_session, saved, **filters):
    listed = await companies_service.list_companies(
        db_session,
        user_id=saved.user,
        goal_id=saved.goal,
        search=filters.pop("search", None),
        stage=None,
        sort=filters.pop("sort", CompanySort.domain_asc),
        page=1,
        page_size=20,
        **filters,
    )
    return [item.domain for item in listed.items]


async def test_the_list_filters_and_sorts_by_what_the_job_says(db_session, saved):
    await saved("a.com", score=60, days=3)
    await saved("b.com", score=90, days=40, title="Data Engineer")
    await saved("c.com", score=None, days=None, facts=JobFacts(place="Oslo", workplace="remote"))

    assert await _domains(db_session, saved, sort=CompanySort.fit_desc) == [
        "b.com",
        "a.com",
        "c.com",
    ]
    assert await _domains(db_session, saved, sort=CompanySort.posted_desc) == [
        "a.com",
        "b.com",
        "c.com",
    ]
    assert await _domains(db_session, saved, workplace="remote") == ["c.com"]
    assert await _domains(db_session, saved, posted_within_days=30) == ["a.com"]
    assert await _domains(db_session, saved, search="data eng") == ["b.com"]
    assert await _domains(db_session, saved, search="oslo") == ["c.com"]


async def test_the_list_can_leave_out_what_a_search_just_saved(db_session, saved):
    started = datetime.now(UTC)
    (await saved("old.com")).created_at = started - timedelta(days=1)
    (await saved("new.com")).created_at = started + timedelta(seconds=5)
    await db_session.flush()
    assert await _domains(db_session, saved, saved_before=started) == ["old.com"]


async def test_best_match_first_keeps_another_city_after_the_jobs_in_reach(db_session, saved):
    away = JobFacts(place="Oslo", other_city=True)
    await saved("away.com", score=95, facts=away)
    await saved("near.com", score=40)
    await saved("best.com", score=80)
    listed = await _domains(db_session, saved, sort=CompanySort.fit_desc)
    assert listed == ["best.com", "near.com", "away.com"]


async def test_a_checked_site_with_no_job_is_not_counted_as_one(db_session, saved):
    job = await saved("job.com")
    lead = await saved("lead.com", title=None)
    ids, user = [job.id, lead.id], saved.user
    leads = await companies_db.without_opening(db_session, user_id=user, company_ids=ids)
    assert leads == {lead.id}
    assert await companies_db.without_opening(db_session, user_id=user, company_ids=[]) == set()


@pytest.mark.parametrize(("workplace", "other_city"), [("remote", False), (None, True)])
async def test_a_job_known_to_be_remote_is_not_placed_in_another_city(saved, workplace, other_city):
    company = await saved("acme.com", facts=JobFacts(workplace=workplace, office_days="kept"))
    posting = RolePosting(
        title="Backend Engineer", url="https://acme.example/1", location="Sialkot, Pakistan"
    )
    person = PROFILE.model_copy(update={"work_preference": []})
    facts = match_rescore.rescored(company, [posting], person, NO_RULES)["match_facts"]
    assert facts["other_city"] is other_city
    assert (facts["gap"] == "In Sialkot, not Lahore") is other_city
    assert facts["office_days"] == "kept"
