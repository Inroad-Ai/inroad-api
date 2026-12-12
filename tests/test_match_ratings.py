"""Good fit / not for me (services/match_ratings.py): what a rating hides at
once, what it sends to inroad-intelligence, and what comes back. Real
Postgres; intelligence is scripted (tests/fake_intelligence.py)."""

from __future__ import annotations

import pytest

from app.core.errors import AppError
from app.schemas.dossier import CompanyDossier, HiringResult, RolePosting
from app.schemas.match_rating import RatingIn
from app.services import companies as companies_service
from app.services import match_ratings, overview_insights
from app.services.preference_fit import Learned
from tests.fake_intelligence import FakeIntelligence, same_session
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user
from tests.test_contacts import _owner

REMOTE = {"location": "Remote - Worldwide", "workplace_type": "remote"}
POSTINGS = [
    RolePosting(title="Backend Engineer", url="https://b/1", skills=["Python"], **REMOTE),
    RolePosting(title="Backend Engineer (PHP)", url="https://b/2", skills=["PHP"], **REMOTE),
    RolePosting(title="Python Backend Developer", url="https://b/3", skills=["Python"], **REMOTE),
]


@pytest.fixture(autouse=True)
def queued(monkeypatch) -> list[tuple]:
    """The sync each rating asks for, instead of a real arq queue."""
    jobs: list[tuple] = []

    class Pool:
        async def enqueue_job(self, name, *args, **kwargs):
            jobs.append((name, *args))

    monkeypatch.setattr(match_ratings, "get_arq_pool", lambda: Pool())
    return jobs


async def _company(db, owner, domain="acme.com", postings=POSTINGS):
    dossier = CompanyDossier(
        domain=domain, hiring=HiringResult(is_hiring=True, role_postings=postings)
    )
    return await companies_service.save_research_result(
        db, user_id=owner, dossier=dossier, goal_id=await goal_id_for(db, owner)
    )


async def _rate(db, owner, company, verdict="down", reasons=(), role_key=""):
    body = RatingIn(role_key=role_key, verdict=verdict, reasons=list(reasons))
    return await match_ratings.rate(
        db, user_id=owner, company_id=company.id, body=body, goal_id=await goal_id_for(db, owner)
    )


async def _detail(db, owner, company):
    return await companies_service.get_company_detail(
        db, user_id=owner, company_id=company.id, goal_id=await goal_id_for(db, owner)
    )


async def test_a_role_rated_not_for_me_leaves_the_fitting_roles_at_once(db_session, queued):
    owner = await _owner(db_session, "hide@ratings.test", skills=("Python", "PHP"))
    company = await _company(db_session, owner)
    first = (await _detail(db_session, owner, company)).fitting_roles[0]

    rating = await _rate(db_session, owner, company, reasons=["wrong_role"], role_key=first.key)

    detail = await _detail(db_session, owner, company)
    assert first.key not in {role.key for role in detail.fitting_roles}
    assert (rating.role_title, rating.reasons) == (first.title, ["wrong_role"])
    assert [r.role_key for r in detail.ratings] == [first.key]
    assert queued == [("sync_ratings", str(owner))]


async def test_rating_again_replaces_and_undo_brings_the_role_back(db_session):
    owner = await _owner(db_session, "undo@ratings.test", skills=("Python", "PHP"))
    company = await _company(db_session, owner)
    key = (await _detail(db_session, owner, company)).fitting_roles[0].key

    await _rate(db_session, owner, company, role_key=key)
    await _rate(db_session, owner, company, verdict="up", role_key=key)
    assert [r.verdict for r in (await _detail(db_session, owner, company)).ratings] == ["up"]

    await match_ratings.withdraw(
        db_session,
        user_id=owner,
        company_id=company.id,
        role_key=key,
        goal_id=await goal_id_for(db_session, owner),
    )
    detail = await _detail(db_session, owner, company)
    assert detail.ratings == [] and key in {role.key for role in detail.fitting_roles}


async def test_a_good_fit_role_moves_to_the_top(db_session):
    owner = await _owner(db_session, "up@ratings.test", skills=("Python", "PHP"))
    company = await _company(db_session, owner)
    last = (await _detail(db_session, owner, company)).fitting_roles[-1]

    await _rate(db_session, owner, company, verdict="up", role_key=last.key)

    assert (await _detail(db_session, owner, company)).fitting_roles[0].key == last.key


async def test_the_overview_knows_how_its_next_steps_were_rated(db_session):
    owner = await _owner(db_session, "seeded@ratings.test", skills=("Python",))
    company = await _company(db_session, owner)
    (step,) = (
        await overview_insights.overview(
            db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
        )
    ).next_steps
    await _rate(db_session, owner, company, verdict="up", role_key=step.role_key)

    (step,) = (
        await overview_insights.overview(
            db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
        )
    ).next_steps

    assert step.role_rating is not None and step.role_rating.verdict == "up"
    assert step.match_score is not None and step.match_band


async def test_a_company_rated_not_for_me_leaves_the_overview(db_session):
    owner = await _owner(db_session, "company@ratings.test", skills=("Python",))
    passed = await _company(db_session, owner, "passed.com")
    await _company(db_session, owner, "kept.com")

    rating = await _rate(db_session, owner, passed)

    found = await overview_insights.overview(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )
    assert rating.reasons == ["not_this_company"]
    assert [step.domain for step in found.next_steps] == ["kept.com"]
    assert found.companies_considered == 1


async def test_ratings_are_per_user(db_session):
    owner = await _owner(db_session, "mine@ratings.test", skills=("Python",))
    other = await make_user(db_session, "theirs@ratings.test")
    company = await _company(db_session, owner)

    with pytest.raises(AppError) as error:
        await _rate(db_session, other, company)
    assert error.value.code == "company_not_found"

    found = await match_ratings.learning(
        db_session, user_id=other, goal_id=await goal_id_for(db_session, other)
    )
    assert found.ratings == 0


async def test_learning_reads_the_goal_it_is_asked_for(db_session):
    from app.goals import service as goals_service
    from app.goals.schemas import GoalCreate

    owner = await _owner(db_session, "goals@ratings.test", skills=("Python",))
    company = await _company(db_session, owner)
    await _rate(db_session, owner, company)
    other = await goals_service.create_goal(
        db_session, user_id=owner, body=GoalCreate(journey="job_seeker", title="Second search")
    )

    first = await match_ratings.learning(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )
    second = await match_ratings.learning(db_session, user_id=owner, goal_id=other.id)

    assert (first.ratings, second.ratings) == (1, 0)


async def test_a_role_that_is_not_in_the_research_is_refused(db_session):
    owner = await _owner(db_session, "gone@ratings.test")
    company = await _company(db_session, owner)

    with pytest.raises(AppError) as error:
        await _rate(db_session, owner, company, role_key="no-such-role")

    assert error.value.code == "role_not_found"


def test_reasons_go_with_not_for_me_only():
    with pytest.raises(ValueError):
        RatingIn(verdict="up", reasons=["wrong_stack"])


async def test_the_sync_sends_role_facts_and_keeps_what_was_learned(db_session):
    owner = await _owner(db_session, "sync@ratings.test", skills=("Python", "PHP"))
    company = await _company(db_session, owner)
    php = next(
        r for r in (await _detail(db_session, owner, company)).fitting_roles if "PHP" in r.title
    )
    await _rate(db_session, owner, company, reasons=["wrong_stack"], role_key=php.key)
    fake = FakeIntelligence()
    fake.learned = {"avoid_skills": [{"value": "PHP", "evidence": 2}], "rated_down": 1}

    assert await match_ratings.push_user(db_session, fake.client(), user_id=owner)

    (sent,) = fake.ratings[str(owner)]
    assert sent["domain"] == "acme.com" and sent["skills"] == ["PHP"]
    assert (sent["family"], sent["level"], sent["reasons"]) == ("backend", "mid", ["wrong_stack"])
    assert not {"user_id", "target_roles", "location"} & sent.keys()
    learned = await match_ratings.learning(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )
    assert [(i.label, i.evidence) for i in learned.showing_fewer] == [("PHP roles", 2)]
    assert (learned.ratings, learned.updating) == (1, False)
    # Unchanged since: nothing to send.
    assert not await match_ratings.push_user(db_session, fake.client(), user_id=owner)


async def test_what_was_learned_hides_roles_never_rated(db_session):
    owner = await _owner(db_session, "learned@ratings.test", skills=("Python", "PHP"))
    rated = await _company(db_session, owner, "rated.com")
    other = await _company(db_session, owner, "other.com")
    key = (await _detail(db_session, owner, rated)).fitting_roles[0].key
    await _rate(db_session, owner, rated, reasons=["wrong_stack"], role_key=key)
    fake = FakeIntelligence()
    fake.learned = {"avoid_skills": [{"value": "PHP", "evidence": 2}]}
    await match_ratings.push_user(db_session, fake.client(), user_id=owner)

    titles = [r.title for r in (await _detail(db_session, owner, other)).fitting_roles]

    assert "Backend Engineer (PHP)" not in titles and titles


async def test_reset_forgets_everything_and_clears_intelligences_copy(db_session):
    owner = await _owner(db_session, "reset@ratings.test", skills=("Python",))
    company = await _company(db_session, owner)
    await _rate(db_session, owner, company)
    fake = FakeIntelligence()
    fake.learned = {"avoid_families": [{"value": "backend", "evidence": 2}]}
    await match_ratings.push_user(db_session, fake.client(), user_id=owner)

    cleared = await match_ratings.reset(
        db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
    )

    assert cleared.ratings == 0
    assert (
        await match_ratings.taught(
            db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
        )
    ).learned == Learned()
    assert (await _detail(db_session, owner, company)).fitting_roles
    assert await match_ratings.push_user(db_session, fake.client(), user_id=owner)
    assert fake.ratings[str(owner)] == []
    assert (
        await match_ratings.learning(
            db_session, user_id=owner, goal_id=await goal_id_for(db_session, owner)
        )
    ).showing_fewer == []


async def test_one_rejected_user_does_not_hold_up_the_others(db_session):
    first = await _owner(db_session, "a@ratings.test")
    second = await _owner(db_session, "b@ratings.test")
    for owner in (first, second):
        await _rate(db_session, owner, await _company(db_session, owner))
    fake = FakeIntelligence()
    fake.reject.add(str(first))

    report = await match_ratings.push_ratings(same_session(db_session), fake.client())

    assert report == {"ratings_pushed": 1, "ratings_rejected": 1}
    assert list(fake.ratings) == [str(second)]
