from contextlib import asynccontextmanager

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.goals import dispatch, runs, service
from app.goals.schemas import GoalCreate
from app.jobs import match_companies as match_job
from app.jobs import pipeline_job
from app.services import matching as matching_service
from app.services import pipeline_runs as pipeline_runs_service
from tests.helpers import make_user


class FakePool:
    def __init__(self):
        self.enqueued = []

    async def enqueue_job(self, name, *args):
        self.enqueued.append((name, args))


@pytest.fixture
def pool(monkeypatch):
    fake = FakePool()
    monkeypatch.setattr(pipeline_runs_service, "get_arq_pool", lambda: fake)
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: fake)
    return fake


async def _goal(db, user_id, title, **intent):
    return await service.create_goal(
        db, user_id=user_id, body=GoalCreate(journey="job_seeker", title=title, intent=intent)
    )


async def _save_matches(db, run, company_ids):
    step = await pipeline_step_db.start_step(db, pipeline_run_id=run.id, step_name="save_matches")
    await pipeline_step_db.finish_step(
        db, step_id=step.id, status="succeeded", output={"saved_company_ids": company_ids}
    )


async def test_two_goals_run_at_once_and_a_repeat_returns_the_active_run(db_session, pool):
    user = await make_user(db_session, "a@example.com")
    first = await _goal(db_session, user, "Backend")
    second = await _goal(db_session, user, "Data")

    run_a = await runs.start_goal_run(
        db_session, user_id=user, goal_id=first.id, kind="company_match"
    )
    run_b = await runs.start_goal_run(
        db_session, user_id=user, goal_id=second.id, kind="company_match"
    )
    again = await runs.start_goal_run(
        db_session, user_id=user, goal_id=first.id, kind="company_match"
    )

    assert run_a.id != run_b.id
    assert again.id == run_a.id
    assert (run_a.goal_id, run_b.goal_id) == (first.id, second.id)
    assert [args for _, args in pool.enqueued] == [
        (str(run_a.id), str(user), str(first.id)),
        (str(run_b.id), str(user), str(second.id)),
    ]


async def test_a_goals_matches_never_appear_under_another_goal(db_session, pool):
    user = await make_user(db_session, "a@example.com")
    first = await _goal(db_session, user, "Backend")
    second = await _goal(db_session, user, "Data")
    run_a = await runs.start_goal_run(
        db_session, user_id=user, goal_id=first.id, kind="company_match"
    )
    run_b = await runs.start_goal_run(
        db_session, user_id=user, goal_id=second.id, kind="company_match"
    )
    shared_domain_id = "11111111-1111-1111-1111-111111111111"
    await _save_matches(db_session, run_a, [shared_domain_id])
    await _save_matches(db_session, run_b, [])

    latest_a = await matching_service.get_latest_match_run(
        db_session, user_id=user, goal_id=first.id
    )
    latest_b = await matching_service.get_latest_match_run(
        db_session, user_id=user, goal_id=second.id
    )
    listed_b = await matching_service.list_match_runs(
        db_session, user_id=user, goal_id=second.id, limit=20
    )

    assert [str(i) for i in latest_a.matched_company_ids] == [shared_domain_id]
    assert latest_b.matched_company_ids == []
    assert [item.id for item in listed_b.items] == [run_b.id]
    with pytest.raises(AppError) as wrong_goal:
        await matching_service.get_match_run(
            db_session, user_id=user, goal_id=second.id, run_id=run_a.id
        )
    assert wrong_goal.value.status_code == 404


async def test_another_users_goal_cannot_be_run_or_read(db_session, pool):
    owner = await make_user(db_session, "owner@example.com")
    other = await make_user(db_session, "other@example.com")
    goal = await _goal(db_session, owner, "Backend")
    run = await runs.start_goal_run(
        db_session, user_id=owner, goal_id=goal.id, kind="company_match"
    )

    for call in (
        runs.start_goal_run(db_session, user_id=other, goal_id=goal.id, kind="company_match"),
        runs.get_goal_run(db_session, user_id=other, goal_id=goal.id, run_id=run.id),
        runs.get_latest_goal_run(db_session, user_id=other, goal_id=goal.id, kind="company_match"),
    ):
        with pytest.raises(AppError) as denied:
            await call
        assert denied.value.status_code == 404


async def test_a_paused_goal_cannot_start_a_run_and_a_foreign_kind_is_refused(db_session, pool):
    user = await make_user(db_session, "a@example.com")
    goal = await _goal(db_session, user, "Backend")

    with pytest.raises(AppError) as unknown:
        await runs.start_goal_run(db_session, user_id=user, goal_id=goal.id, kind="not_a_kind")
    await service.pause_goal(db_session, user_id=user, goal_id=goal.id)
    with pytest.raises(AppError) as paused:
        await runs.start_goal_run(db_session, user_id=user, goal_id=goal.id, kind="company_match")

    assert unknown.value.code == "unknown_run_kind"
    assert paused.value.code == "goal_not_active"
    assert pool.enqueued == []


async def test_a_failed_run_leaves_the_other_goals_run_alone(db_session, pool):
    user = await make_user(db_session, "a@example.com")
    first = await _goal(db_session, user, "Backend")
    second = await _goal(db_session, user, "Data")
    run_a = await runs.start_goal_run(
        db_session, user_id=user, goal_id=first.id, kind="company_match"
    )
    run_b = await runs.start_goal_run(
        db_session, user_id=user, goal_id=second.id, kind="company_match"
    )

    await pipeline_run_db.mark_finished(
        db_session, run_id=run_a.id, status="failed", error="x", error_code="internal_error"
    )

    latest_b = await runs.get_latest_goal_run(
        db_session, user_id=user, goal_id=second.id, kind="company_match"
    )
    assert latest_b.id == run_b.id and latest_b.status == "pending"
    restarted = await runs.start_goal_run(
        db_session, user_id=user, goal_id=first.id, kind="company_match"
    )
    assert restarted.id != run_a.id


async def test_the_match_job_searches_from_the_goals_intent_not_the_profile(
    db_session, monkeypatch
):
    @asynccontextmanager
    async def session_factory():
        yield db_session

    monkeypatch.setattr(pipeline_job, "async_session_factory", session_factory)
    user = await make_user(db_session, "a@example.com")
    goal = await _goal(db_session, user, "Backend", target_roles=["Platform Engineer"])
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=goal.id, kind="company_match"
    )
    seen = []

    class FakeGraph:
        async def ainvoke(self, state):
            seen.append(state)

    monkeypatch.setattr(match_job, "build_company_match_graph", lambda: FakeGraph())
    monkeypatch.setattr(match_job, "_provider_if_needed", lambda: None)

    await match_job.match_companies({}, str(run.id), str(user), str(goal.id))

    assert seen[0].goal_id == goal.id
    assert seen[0].profile.target_roles == ["Platform Engineer"]


async def test_a_run_that_needs_params_cannot_be_started_from_a_goal_alone(db_session, pool):
    user = await make_user(db_session, "needs@example.com")
    goal = await _goal(db_session, user, "Backend")

    with pytest.raises(AppError) as refused:
        await runs.start_goal_run(db_session, user_id=user, goal_id=goal.id, kind="outreach_draft")
    assert refused.value.code == "unknown_run_kind"

    started = await runs.start_goal_run(
        db_session, user_id=user, goal_id=goal.id, kind="company_match"
    )
    assert started.kind == "company_match"


async def test_a_new_meet_people_goal_starts_its_first_search(db_session, pool):
    user = await make_user(db_session, "first-search@example.com")
    goal = await service.create_goal(
        db_session,
        user_id=user,
        body=GoalCreate(journey="meet_people", title="Meet people", intent={"who": "Founders"}),
    )

    run = await runs.start_first_search(db_session, user_id=user, goal=goal)

    assert run is not None and run.kind == "meet_people_find"
    assert [name for name, _ in pool.enqueued] == ["find_people_job"]


async def test_a_job_search_goal_without_its_required_facts_does_not_search_when_created(
    db_session, pool
):
    user = await make_user(db_session, "no-first-search@example.com")
    goal = await _goal(db_session, user, "Backend")

    assert await runs.start_first_search(db_session, user_id=user, goal=goal) is None
    assert pool.enqueued == []


@pytest.mark.parametrize(("level", "starts"), [("good", True), ("not_ready", False)])
async def test_a_new_job_search_goal_starts_searching_once_the_profile_is_ready(
    db_session, pool, monkeypatch, level, starts
):
    from types import SimpleNamespace

    from app.pipelines.job_seeker.services import readiness

    async def _ready(db, *, user_id):
        return SimpleNamespace(level=level)

    monkeypatch.setattr(readiness, "get_readiness", _ready)
    user = await make_user(db_session, f"ready-{level}@example.com")
    goal = await _goal(db_session, user, "Backend")

    run = await runs.start_first_search(db_session, user_id=user, goal=goal)

    assert (run is not None and run.kind == "company_match") is starts


async def test_a_new_job_search_goal_spends_the_find_matches_allowance(
    db_session, pool, monkeypatch
):
    from types import SimpleNamespace

    from app.pipelines.job_seeker.services import readiness

    async def _ready(db, *, user_id):
        return SimpleNamespace(level="good")

    charged: list[str] = []

    async def _enforce(policy, key):
        charged.append(policy.name)
        raise AppError("rate_limited", "Slow down.", status_code=429)

    monkeypatch.setattr(readiness, "get_readiness", _ready)
    monkeypatch.setattr(runs, "enforce", _enforce)
    user = await make_user(db_session, "quota-first@example.com")
    goal = await _goal(db_session, user, "Backend")

    assert await runs.start_first_search(db_session, user_id=user, goal=goal) is None
    assert charged and pool.enqueued == []


async def test_a_queue_that_is_down_fails_the_run_and_logs_why(
    db_session, pool, monkeypatch, caplog
):
    user = await make_user(db_session, "queue-down@example.com")
    goal = await _goal(db_session, user, "Backend")

    async def down(name, *args):
        raise RedisConnectionError("connection refused")

    monkeypatch.setattr(pool, "enqueue_job", down)
    with pytest.raises(AppError) as refused:
        await runs.start_goal_run(db_session, user_id=user, goal_id=goal.id, kind="company_match")

    assert refused.value.code == "queue_unavailable"
    assert "queue unavailable, company_match run failed" in caplog.text
    assert "connection refused" in caplog.text
    latest = await runs.get_latest_goal_run(
        db_session, user_id=user, goal_id=goal.id, kind="company_match"
    )
    assert (latest.status, latest.error_code) == ("failed", "queue_unavailable")
