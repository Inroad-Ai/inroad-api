"""A job search handed to inroad-agents runs this service's own nodes: the
search keeps what fit, the save stage saves and researches it, and the run
reads like one from the fixed pipeline."""

from __future__ import annotations

import json

import pytest

from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.goals import db as goals_db
from app.pipelines.job_seeker.services import agent_search
from app.services import matching as matching_service
from tests.career_arc_builders import FakeRedis
from tests.goal_helpers import goal_for
from tests.helpers import make_user
from tests.test_match_discovery import (  # noqa: F401 - the fixture is used by name
    Discovery,
    _candidate,
    _use,
    sourcing_backends,
)

INTENT = {"target_roles": ["Backend Engineer"], "work_preference": ["remote"], "skills": ["Python"]}


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(agent_search, "get_arq_pool", lambda: fake)
    return fake


async def _search_goal(db_session, email: str, intent=INTENT):
    user = await make_user(db_session, email)
    await goal_for(db_session, user)  # the default search, so this one keeps its own intent
    goal = await goals_db.create_goal(
        db_session, user_id=user, journey="job_seeker", title="Backend", intent=intent
    )
    return user, goal


async def _status(redis, run_id, stage):
    return json.loads(redis.values[f"inroad:job-seeker-agent:{run_id}:{stage}"])


async def test_search_then_save_reads_like_the_fixed_pipeline(
    db_session,
    monkeypatch,
    redis,
    sourcing_backends,  # noqa: F811 - the imported fixture, by name
):
    user, goal = await _search_goal(db_session, "agent-search@pipeline.test")
    _use(
        monkeypatch,
        Discovery(
            [
                _candidate("acme.com", ["Backend Engineer"], snippet="Python"),
                _candidate("sales.com", ["Account Executive"]),
            ]
        ),
    )
    run = await agent_search.open_run(db_session, user_id=user, goal_id=goal.id)

    await agent_search.run_stage(db_session, user_id=user, run_id=run.id, stage="search")
    searched = await _status(redis, run.id, "search")
    assert searched["status"] == "done"
    assert searched["counts"] == {"candidates": 1}
    assert searched["preview"][0]["domain"] == "acme.com"

    await agent_search.run_stage(db_session, user_id=user, run_id=run.id, stage="save")
    saved = await _status(redis, run.id, "save")
    assert saved == {"status": "done", "counts": {"saved": 1, "researched": 1}}
    assert sourcing_backends == ["acme.com"]

    result = await matching_service.get_match_run(
        db_session, user_id=user, goal_id=goal.id, run_id=run.id
    )
    assert len(result.matched_company_ids) == 1
    assert any("different kind of role" in row.reason for row in result.left_out)


async def test_open_run_is_handed_off_and_reused(db_session, redis):
    user, goal = await _search_goal(db_session, "agent-open@pipeline.test")

    first = await agent_search.open_run(db_session, user_id=user, goal_id=goal.id)
    again = await agent_search.open_run(db_session, user_id=user, goal_id=goal.id)

    assert first.id == again.id
    assert (first.status, first.handed_off_to, first.kind) == (
        "running",
        "inroad-agents",
        "company_match",
    )


async def test_open_run_never_takes_over_a_search_already_running(db_session, redis):
    user, goal = await _search_goal(db_session, "agent-busy@pipeline.test")
    await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=goal.id, kind="company_match"
    )
    with pytest.raises(AppError) as busy:
        await agent_search.open_run(db_session, user_id=user, goal_id=goal.id)
    assert busy.value.code == "match_in_progress"


async def test_only_a_job_search_goal_opens_a_run(db_session, redis):
    user = await make_user(db_session, "agent-founder@pipeline.test")
    founder = await goal_for(db_session, user, "founder")
    with pytest.raises(AppError) as wrong:
        await agent_search.open_run(db_session, user_id=user, goal_id=founder.id)
    assert wrong.value.code == "not_a_job_search"


async def test_a_paused_goal_is_refused_apart_from_a_busy_one(db_session, redis):
    user, goal = await _search_goal(db_session, "agent-paused@pipeline.test")
    goal.status = "paused"
    await db_session.flush()
    with pytest.raises(AppError) as paused:
        await agent_search.open_run(db_session, user_id=user, goal_id=goal.id)
    assert (paused.value.code, paused.value.status_code) == ("goal_not_active", 422)


async def test_a_run_not_handed_off_is_refused(db_session, redis):
    user, goal = await _search_goal(db_session, "agent-mine@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=goal.id, kind="company_match"
    )
    await agent_search.run_stage(db_session, user_id=user, run_id=run.id, stage="search")
    assert (await _status(redis, run.id, "search"))["status"] == "failed"


async def test_no_target_roles_fails_with_a_reason(db_session, redis):
    user, goal = await _search_goal(db_session, "agent-roles@pipeline.test", intent={})
    run = await agent_search.open_run(db_session, user_id=user, goal_id=goal.id)
    await agent_search.run_stage(db_session, user_id=user, run_id=run.id, stage="search")
    assert await _status(redis, run.id, "search") == {
        "status": "failed",
        "error": "no_target_roles",
    }


async def test_save_before_search_fails(db_session, redis):
    user, goal = await _search_goal(db_session, "agent-order@pipeline.test")
    run = await agent_search.open_run(db_session, user_id=user, goal_id=goal.id)
    await agent_search.run_stage(db_session, user_id=user, run_id=run.id, stage="save")
    assert (await _status(redis, run.id, "save"))["error"] == "job_search_missing"


async def test_unknown_stage_is_refused(redis):
    import uuid

    with pytest.raises(AppError) as unknown:
        await agent_search.start(user_id=uuid.uuid4(), run_id=uuid.uuid4(), stage="drafts")
    assert unknown.value.code == "unknown_job_search_stage"
