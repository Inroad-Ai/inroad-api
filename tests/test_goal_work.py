"""GET /api/goals/{id}/work, GET /api/settings/usage, and the address a profile keeps."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.core.errors import AppError
from app.core.rate_limit import enforce
from app.core.rate_limit_policies import MATCH_PER_USER
from app.db import pipeline_step as step_db
from app.models.company import Company
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.profile import Profile
from app.services import goal_work, research_jobs, usage
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user
from tests.test_research_jobs import FakeRedis

pytestmark = pytest.mark.asyncio
NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(goal_work, "get_arq_pool", lambda: fake)
    return fake


async def _run(db, user, goal, kind="company_match", status="completed", minutes=0, **more):
    ended = None if status in ("pending", "running") else NOW - timedelta(minutes=minutes)
    run = PipelineRun(
        user_id=user, goal_id=goal, kind=kind, status=status, finished_at=ended, **more
    )
    db.add(run)
    await db.flush()
    return run


async def test_running_and_finished_work_with_what_came_of_it(db_session, redis):
    user = await make_user(db_session, "work@example.com")
    goal = await goal_id_for(db_session, user)
    company = Company(user_id=user, goal_id=goal, domain="stripe.com")
    db_session.add(company)
    await db_session.flush()
    person = Person(
        user_id=user,
        goal_id=goal,
        company_id=company.id,
        name="Sara Khan",
        role_category="recruiter",
        dedup_key="sara khan",
    )
    db_session.add(person)
    await db_session.flush()
    found = await _run(db_session, user, goal, minutes=3)
    step = await step_db.start_step(db_session, pipeline_run_id=found.id, step_name="save_matches")
    await step_db.finish_step(
        db_session, step_id=step.id, status="succeeded", output={"saved_company_ids": ["a", "b"]}
    )
    await _run(
        db_session, user, goal, "outreach_draft", "failed", 1,
        params={"person_id": str(person.id)}, error="No email yet.",
    )  # fmt: skip
    await _run(
        db_session, user, goal, "job_people_find", "running",
        params={"company_id": str(company.id)},
    )  # fmt: skip

    out = await goal_work.read(db_session, user_id=user, goal_id=goal)

    assert [(w.kind, w.about, w.company_id) for w in out.running] == [
        ("contact_search", "Stripe", company.id)
    ]
    assert [(w.kind, w.status, w.about, w.found, w.error) for w in out.finished] == [
        ("draft", "failed", "Sara Khan", None, "No email yet."),
        ("job_search", "completed", None, 2, None),
    ]


async def test_only_the_last_five_and_only_this_goal(db_session, redis):
    user = await make_user(db_session, "five@example.com")
    goal = await goal_id_for(db_session, user)
    other = await goal_id_for(db_session, user, "founder")
    for minutes in range(7):
        await _run(db_session, user, goal, minutes=minutes)
    await _run(db_session, user, other, "founder_customers", "running", params={"profile": {}})

    out = await goal_work.read(db_session, user_id=user, goal_id=goal)

    assert out.running == []
    assert [w.finished_at for w in out.finished] == [NOW - timedelta(minutes=m) for m in range(5)]


async def test_someone_elses_goal_is_not_found(db_session, redis):
    owner = await make_user(db_session, "owner@example.com")
    goal = await goal_id_for(db_session, owner)
    with pytest.raises(AppError):
        await goal_work.read(db_session, user_id=uuid4(), goal_id=goal)


async def test_a_company_being_read_again_shows_until_it_ends(db_session, redis):
    user = await make_user(db_session, "read@example.com")
    goal = await goal_id_for(db_session, user)
    await research_jobs.start(redis, user_id=user, goal_id=goal, domain="stripe.com")

    out = await goal_work.read(db_session, user_id=user, goal_id=goal)
    assert [(w.id, w.kind, w.about) for w in out.running] == [
        ("research:stripe.com", "company_research", "Stripe")
    ]

    await research_jobs._set_state(redis, user, goal, "stripe.com", status="failed")
    out = await goal_work.read(db_session, user_id=user, goal_id=goal)
    assert out.running == []
    assert out.finished[0].status == "failed" and out.finished[0].finished_at


async def test_runs_still_show_when_redis_is_down(db_session, monkeypatch):
    def down():
        raise RuntimeError("arq pool not started")

    monkeypatch.setattr(goal_work, "get_arq_pool", down)
    user = await make_user(db_session, "down@example.com")
    goal = await goal_id_for(db_session, user)
    await _run(db_session, user, goal, status="pending")
    out = await goal_work.read(db_session, user_id=user, goal_id=goal)
    assert [w.status for w in out.running] == ["running"]


async def test_usage_counts_what_was_used_and_adds_nothing():
    user = uuid4()
    for _ in range(2):
        await enforce(MATCH_PER_USER, str(user))
    first = await usage.read(user_id=user)
    again = await usage.read(user_id=user)
    jobs = first.items[0]
    assert (jobs.key, jobs.used, jobs.limit, jobs.period) == (
        "job_searches",
        2,
        MATCH_PER_USER.limit,
        "hour",
    )
    assert jobs.resets_in > 0
    assert first == again
    assert {item.used for item in first.items[1:]} == {0}


async def test_a_street_is_never_saved_and_never_read_back(db_session):
    user = await make_user(db_session, "home@example.com")
    street = "House 12, Street 4, DHA, Lahore, Punjab, Pakistan"
    profile = Profile(
        user_id=user, first_name="A", last_name="B", email="home@example.com", location=street
    )
    db_session.add(profile)
    await db_session.flush()
    raw = text("select location from profiles where user_id = :u")
    assert await db_session.scalar(raw, {"u": user}) == "Lahore, Punjab, Pakistan"

    # A row saved before this change still has the street in the table.
    await db_session.execute(
        text("update profiles set location = :l where user_id = :u"), {"l": street, "u": user}
    )
    await db_session.refresh(profile)
    assert profile.location == "Lahore, Punjab, Pakistan"
