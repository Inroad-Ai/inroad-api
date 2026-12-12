"""db/pipeline_run.py and db/pipeline_step.py against the real test
database (see conftest.py's db_session fixture). The one thing worth
proving carefully is claim_run's atomicity - that's the actual mechanism
behind "an arq retry doesn't run the graph twice," not just a comment."""

from __future__ import annotations

import uuid

from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from tests.helpers import make_user


async def test_create_and_get_pipeline_run(db_session):
    owner = await make_user(db_session, "runs@pipeline.test")

    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=None, kind="company_match"
    )

    assert run.status == "pending"
    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=owner, run_id=run.id)
    assert fetched is not None
    assert fetched.id == run.id


async def test_get_pipeline_run_404s_for_another_users_run(db_session):
    owner = await make_user(db_session, "owner@pipeline.test")
    other = await make_user(db_session, "other@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=None, kind="company_match"
    )

    assert await pipeline_run_db.get_pipeline_run(db_session, user_id=other, run_id=run.id) is None
    assert (
        await pipeline_run_db.get_pipeline_run(db_session, user_id=owner, run_id=uuid.uuid4())
        is None
    )


async def test_find_active_run_sees_pending_and_running_not_terminal(db_session):
    owner = await make_user(db_session, "active@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=None, kind="company_match"
    )

    active = await pipeline_run_db.find_active_run(
        db_session, user_id=owner, goal_id=None, kind="company_match"
    )
    assert active is not None and active.id == run.id

    await pipeline_run_db.mark_finished(db_session, run_id=run.id, status="completed")

    assert (
        await pipeline_run_db.find_active_run(
            db_session, user_id=owner, goal_id=None, kind="company_match"
        )
        is None
    )


async def test_claim_run_is_atomic_pending_to_running(db_session):
    """The guarantee an arq retry depends on: only the first claim succeeds."""
    owner = await make_user(db_session, "claim@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=None, kind="company_match"
    )

    first = await pipeline_run_db.claim_run(db_session, run_id=run.id)
    second = await pipeline_run_db.claim_run(db_session, run_id=run.id)

    assert first is True
    assert second is False

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=owner, run_id=run.id)
    assert fetched.status == "running"
    assert fetched.started_at is not None


async def test_mark_finished_records_status_and_error(db_session):
    owner = await make_user(db_session, "finish@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=None, kind="company_match"
    )
    await pipeline_run_db.claim_run(db_session, run_id=run.id)

    await pipeline_run_db.mark_finished(
        db_session, run_id=run.id, status="failed", error="no profile yet"
    )

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=owner, run_id=run.id)
    assert fetched.status == "failed"
    assert fetched.error == "no profile yet"
    assert fetched.finished_at is not None


async def test_start_and_finish_step_records_timing_and_output(db_session):
    owner = await make_user(db_session, "steps@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=None, kind="company_match"
    )

    step = await pipeline_step_db.start_step(
        db_session,
        pipeline_run_id=run.id,
        step_name="discover_candidates",
        input={"target_roles": ["Backend Engineer"]},
    )
    assert step.status == "started"
    assert step.finished_at is None

    await pipeline_step_db.finish_step(
        db_session, step_id=step.id, status="succeeded", output={"candidate_count": 3}
    )

    from sqlalchemy import select

    from app.models.pipeline_step import PipelineStep

    result = await db_session.execute(select(PipelineStep).where(PipelineStep.id == step.id))
    finished = result.scalar_one()
    assert finished.status == "succeeded"
    assert finished.output == {"candidate_count": 3}
    assert finished.finished_at is not None


async def test_finish_step_records_error_on_failure(db_session):
    owner = await make_user(db_session, "step-fail@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=None, kind="company_match"
    )
    step = await pipeline_step_db.start_step(
        db_session, pipeline_run_id=run.id, step_name="build_search_queries"
    )

    await pipeline_step_db.finish_step(
        db_session, step_id=step.id, status="failed", error="LLMError: model unavailable"
    )

    from sqlalchemy import select

    from app.models.pipeline_step import PipelineStep

    result = await db_session.execute(select(PipelineStep).where(PipelineStep.id == step.id))
    finished = result.scalar_one()
    assert finished.status == "failed"
    assert finished.error == "LLMError: model unavailable"
