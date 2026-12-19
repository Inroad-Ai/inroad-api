"""app/jobs/match_companies.py: the arq-retry idempotency guard, the
no-profile failure path, and the success path. The job opens its own
session via async_session_factory, so tests monkeypatch that to hand back
the test's own db_session instead of a real connection."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager

import pytest

from app.core.llm.base import BaseLLMProvider
from app.db import pipeline_run as pipeline_run_db
from app.jobs import match_companies as match_companies_module
from app.jobs import pipeline_job
from tests.goal_helpers import goal_for
from tests.helpers import make_user


class FakeProvider(BaseLLMProvider):
    async def generate_structured(self, prompt, schema):
        return schema()


pytestmark = pytest.mark.asyncio


def _patch_session_factory(monkeypatch, db_session) -> None:
    @asynccontextmanager
    async def fake_factory():
        yield db_session

    monkeypatch.setattr(pipeline_job, "async_session_factory", fake_factory)


async def test_job_no_ops_when_run_is_not_pending(db_session, monkeypatch):
    """The arq-retry guarantee: a run that's already running/finished means
    this is a retried invocation, not a new request."""
    _patch_session_factory(monkeypatch, db_session)
    owner = await make_user(db_session, "job-noop@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session,
        user_id=owner,
        goal_id=(await goal_for(db_session, owner)).id,
        kind="company_match",
    )
    await pipeline_run_db.claim_run(db_session, run_id=run.id)  # already running

    called = False

    def unreachable_graph():
        nonlocal called
        called = True
        raise AssertionError("graph should not build when the run wasn't claimed")

    monkeypatch.setattr(match_companies_module, "build_company_match_graph", unreachable_graph)

    await match_companies_module.match_companies({}, str(run.id), str(owner), str(run.goal_id))

    assert called is False


async def test_job_fails_the_run_when_the_goal_is_gone(db_session, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    owner = await make_user(db_session, "job-nogoal@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=None, kind="company_match"
    )

    with pytest.raises(Exception, match="Goal not found"):
        await match_companies_module.match_companies({}, str(run.id), str(owner), str(uuid.uuid4()))

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=owner, run_id=run.id)
    assert fetched.status == "failed"
    assert "Goal not found" in fetched.error


async def test_job_marks_the_run_completed_on_success(db_session, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    from app.goals import db as goals_db

    owner = await make_user(db_session, "job-success@pipeline.test")
    goal = await goals_db.create_goal(
        db_session,
        user_id=owner,
        journey="job_seeker",
        title="Find a role",
        intent={"target_roles": ["Backend Engineer"]},
    )
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=goal.id, kind="company_match"
    )

    from app.models.profile import Profile

    db_session.add(
        Profile(
            user_id=owner,
            first_name="A",
            last_name="B",
            email="job-success@pipeline.test",
            phone="123",
            target_roles=["Backend Engineer"],
        )
    )
    await db_session.commit()

    class FakeGraph:
        async def ainvoke(self, state):
            return {}

    monkeypatch.setattr(match_companies_module, "build_company_match_graph", lambda: FakeGraph())
    monkeypatch.setattr(match_companies_module, "_provider_if_needed", lambda: FakeProvider())

    await match_companies_module.match_companies({}, str(run.id), str(owner), str(run.goal_id))

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=owner, run_id=run.id)
    assert fetched.status == "completed"
    assert fetched.error is None


async def test_job_fails_with_a_clear_message_when_no_target_role_is_set(db_session, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    owner = await make_user(db_session, "job-noroles@pipeline.test")
    goal = await goal_for(db_session, owner)
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=goal.id, kind="company_match"
    )

    with pytest.raises(Exception, match="job titles"):
        await match_companies_module.match_companies({}, str(run.id), str(owner), str(goal.id))

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=owner, run_id=run.id)
    assert fetched.status == "failed"
    assert fetched.error_code == "no_target_roles"
    assert "job titles" in fetched.error
