import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.errors import AppError
from app.core.settings import settings
from app.db import pipeline_run as pipeline_run_db
from app.goals import dispatch, runs, service
from app.goals.schemas import GoalCreate
from app.jobs import dispatch_pending_runs as dispatcher_job
from app.jobs import worker
from app.services import pipeline_runs as pipeline_runs_service
from tests.helpers import make_user


class FakePool:
    def __init__(self):
        self.enqueued = []
        self.down = False

    async def enqueue_job(self, name, *args):
        if self.down:
            raise RedisConnectionError("down")
        self.enqueued.append((name, args))


@pytest.fixture
def pool(monkeypatch):
    fake = FakePool()
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: fake)
    monkeypatch.setattr(pipeline_runs_service, "get_arq_pool", lambda: fake)
    monkeypatch.setattr(settings, "max_concurrent_runs_per_user", 2)
    return fake


async def _goal(db, user, title):
    return await service.create_goal(
        db, user_id=user, body=GoalCreate(journey="job_seeker", title=title)
    )


async def _start(db, user, goal):
    return await runs.start_goal_run(db, user_id=user, goal_id=goal.id, kind="company_match")


async def _three_goals(db, user):
    return [await _goal(db, user, f"goal {n}") for n in range(3)]


async def test_two_goals_run_at_once_and_a_third_waits(db_session, pool):
    user = await make_user(db_session, "a@example.com")
    first, second, third = await _three_goals(db_session, user)

    run_a, run_b, run_c = [await _start(db_session, user, g) for g in (first, second, third)]

    assert [args[0] for _, args in pool.enqueued] == [str(run_a.id), str(run_b.id)]
    assert run_a.enqueued_at is not None and run_b.enqueued_at is not None
    assert (run_c.status, run_c.enqueued_at) == ("pending", None)


async def test_the_dispatcher_starts_the_waiting_run_when_a_slot_frees(db_session, pool):
    user = await make_user(db_session, "a@example.com")
    first, second, third = await _three_goals(db_session, user)
    run_a = await _start(db_session, user, first)
    await _start(db_session, user, second)
    run_c = await _start(db_session, user, third)

    assert await dispatch.dispatch_pending(db_session) == 0

    await pipeline_run_db.claim_run(db_session, run_id=run_a.id)
    await pipeline_run_db.mark_finished(db_session, run_id=run_a.id, status="completed")
    assert await dispatch.dispatch_pending(db_session) == 1
    assert pool.enqueued[-1] == ("match_companies", (str(run_c.id), str(user), str(third.id)))
    assert await dispatch.dispatch_pending(db_session) == 0
    assert len(pool.enqueued) == 3


async def test_a_running_run_holds_its_slot(db_session, pool):
    user = await make_user(db_session, "a@example.com")
    first, second, third = await _three_goals(db_session, user)
    run_a = await _start(db_session, user, first)
    await _start(db_session, user, second)
    await _start(db_session, user, third)
    await pipeline_run_db.claim_run(db_session, run_id=run_a.id)

    assert await dispatch.dispatch_pending(db_session) == 0
    assert await pipeline_run_db.count_in_flight(db_session, user_id=user) == 2


async def test_the_cap_is_per_user(db_session, pool):
    busy = await make_user(db_session, "busy@example.com")
    quiet = await make_user(db_session, "quiet@example.com")
    for goal in (await _three_goals(db_session, busy))[:2]:
        await _start(db_session, busy, goal)

    run = await _start(db_session, quiet, await _goal(db_session, quiet, "mine"))

    assert run.enqueued_at is not None


async def test_user_level_runs_do_not_take_a_slot(db_session, pool):
    user = await make_user(db_session, "a@example.com")
    await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=None, kind="career_arc_parse"
    )
    first, second, _ = await _three_goals(db_session, user)

    assert (await _start(db_session, user, first)).enqueued_at is not None
    assert (await _start(db_session, user, second)).enqueued_at is not None


async def test_a_paused_goals_waiting_run_is_not_dispatched_until_resumed(db_session, pool):
    user = await make_user(db_session, "a@example.com")
    first, second, third = await _three_goals(db_session, user)
    run_a = await _start(db_session, user, first)
    await _start(db_session, user, second)
    run_c = await _start(db_session, user, third)
    await service.pause_goal(db_session, user_id=user, goal_id=third.id)
    await pipeline_run_db.mark_finished(db_session, run_id=run_a.id, status="completed")

    assert await dispatch.dispatch_pending(db_session) == 0

    await service.resume_goal(db_session, user_id=user, goal_id=third.id)
    assert await dispatch.dispatch_pending(db_session) == 1
    assert pool.enqueued[-1][1][0] == str(run_c.id)


async def test_a_queue_outage_leaves_waiting_runs_for_the_next_sweep(db_session, pool):
    user = await make_user(db_session, "a@example.com")
    first, second, third = await _three_goals(db_session, user)
    run_a = await _start(db_session, user, first)
    await _start(db_session, user, second)
    run_c = await _start(db_session, user, third)
    await pipeline_run_db.mark_finished(db_session, run_id=run_a.id, status="completed")

    pool.down = True
    assert await dispatch.dispatch_pending(db_session) == 0
    pool.down = False
    assert await dispatch.dispatch_pending(db_session) == 1
    assert pool.enqueued[-1][1][0] == str(run_c.id)


async def test_a_queue_outage_when_the_user_starts_fails_that_run(db_session, pool):
    user = await make_user(db_session, "a@example.com")
    goal = await _goal(db_session, user, "mine")
    pool.down = True

    with pytest.raises(AppError) as failed:
        await _start(db_session, user, goal)
    assert failed.value.code == "queue_unavailable"

    pool.down = False
    latest = await runs.get_latest_goal_run(
        db_session, user_id=user, goal_id=goal.id, kind="company_match"
    )
    assert latest.status == "failed"
    assert (await _start(db_session, user, goal)).id != latest.id


async def test_a_concurrent_start_gets_the_run_that_won_the_unique_index(
    db_session, pool, monkeypatch
):
    user = await make_user(db_session, "a@example.com")
    goal = await _goal(db_session, user, "mine")
    winner = await _start(db_session, user, goal)
    real = pipeline_run_db.find_active_run
    calls = []

    async def blind_first_time(*args, **kwargs):
        calls.append(1)
        return None if len(calls) == 1 else await real(*args, **kwargs)

    monkeypatch.setattr(pipeline_run_db, "find_active_run", blind_first_time)

    again = await _start(db_session, user, goal)

    assert again.id == winner.id
    assert len(pool.enqueued) == 1


def test_one_dispatcher_runs_at_a_time():
    job = dispatcher_job.cron_job()
    assert job.unique is True and job.job_id == dispatcher_job.JOB_ID
    assert any(
        getattr(c.coroutine, "scheduled_original", c.coroutine)
        is dispatcher_job.dispatch_pending_runs
        for c in worker.WorkerSettings.cron_jobs
    )
