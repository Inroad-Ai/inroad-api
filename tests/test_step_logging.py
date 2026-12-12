"""logged_step in isolation: does it write pipeline_steps on entry and on
exit, success or failure, and does a failure still propagate rather than
being swallowed."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import pytest
from sqlalchemy import select

from app.db import pipeline_run as pipeline_run_db
from app.models.pipeline_step import PipelineStep
from app.pipelines.step_logging import logged_step
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio


@dataclass
class FakeState:
    db: object
    pipeline_run_id: UUID


async def _step_row(db_session, run_id: UUID) -> PipelineStep:
    result = await db_session.execute(
        select(PipelineStep).where(PipelineStep.pipeline_run_id == run_id)
    )
    return result.scalar_one()


async def test_logged_step_records_success_and_output(db_session):
    owner = await make_user(db_session, "logstep-ok@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=None, kind="company_match"
    )

    @logged_step("a_step")
    async def do_thing(state: FakeState) -> dict:
        return {"count": 3}

    result = await do_thing(FakeState(db=db_session, pipeline_run_id=run.id))

    assert result == {"count": 3}
    step = await _step_row(db_session, run.id)
    assert step.step_name == "a_step"
    assert step.status == "succeeded"
    assert step.output == {"count": 3}
    assert step.finished_at is not None


async def test_logged_step_records_failure_and_reraises(db_session):
    owner = await make_user(db_session, "logstep-fail@pipeline.test")
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=owner, goal_id=None, kind="company_match"
    )

    @logged_step("a_failing_step")
    async def do_thing(state: FakeState) -> dict:
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await do_thing(FakeState(db=db_session, pipeline_run_id=run.id))

    step = await _step_row(db_session, run.id)
    assert step.status == "failed"
    assert step.error == "ValueError: boom"
