"""app/jobs/draft_outreach.py: the arq-retry idempotency guard, the failure
path that records the error on the run, and the success path that persists
drafts and the step output. The job opens its own session via
async_session_factory, so tests monkeypatch that to hand back the test's own
db_session instead of a real connection."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.jobs import draft_outreach as draft_outreach_module
from app.services import outreach as outreach_service
from tests.helpers import make_user
from tests.test_outreach import DRAFTED, FakeProvider, _make_company, _make_person, _setup

pytestmark = pytest.mark.asyncio


def _patch_session_factory(monkeypatch, db_session) -> None:
    @asynccontextmanager
    async def fake_factory():
        yield db_session

    monkeypatch.setattr(draft_outreach_module, "async_session_factory", fake_factory)


async def _new_run(db_session, user_id, person_id):
    return await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user_id, kind="outreach_draft"
    )


async def test_job_no_ops_when_run_is_not_pending(db_session, monkeypatch):
    """A run that is already running or finished means this is a retried
    invocation, not a new request, so it must not draft (or bill) again."""
    _patch_session_factory(monkeypatch, db_session)
    user_id, person = await _setup(db_session, email="job-noop@outreach.test")
    run = await _new_run(db_session, user_id, person.id)
    await pipeline_run_db.claim_run(db_session, run_id=run.id)  # already running

    def unreachable_provider():
        raise AssertionError("provider should not build when the run wasn't claimed")

    monkeypatch.setattr(draft_outreach_module, "get_llm_provider", unreachable_provider)

    await draft_outreach_module.draft_outreach_job({}, str(run.id), str(user_id), str(person.id), 0)

    assert await outreach_db.list_drafts(db_session, user_id=user_id, person_id=person.id) == []


async def test_job_records_the_error_on_the_run_and_reraises(db_session, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "job-noprofile@outreach.test")
    company = await _make_company(db_session, user_id)
    person = await _make_person(db_session, user_id, company.id)  # no profile saved
    run = await _new_run(db_session, user_id, person.id)

    monkeypatch.setattr(draft_outreach_module, "get_llm_provider", lambda: FakeProvider(DRAFTED))

    with pytest.raises(AppError):
        await draft_outreach_module.draft_outreach_job(
            {}, str(run.id), str(user_id), str(person.id), 0
        )

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
    assert fetched.status == "failed"
    assert fetched.error == "profile_not_found"


async def test_job_persists_drafts_and_step_output_on_success(db_session, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    user_id, person = await _setup(db_session, email="job-success@outreach.test")
    run = await _new_run(db_session, user_id, person.id)

    monkeypatch.setattr(draft_outreach_module, "get_llm_provider", lambda: FakeProvider(DRAFTED))

    await draft_outreach_module.draft_outreach_job({}, str(run.id), str(user_id), str(person.id), 0)

    fetched = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
    assert fetched.status == "completed"
    assert fetched.error is None

    drafts = await outreach_db.list_drafts(db_session, user_id=user_id, person_id=person.id)
    assert len(drafts) == 2

    step = await pipeline_step_db.get_latest_step(
        db_session, pipeline_run_id=run.id, step_name="draft_outreach"
    )
    assert step.status == "succeeded"
    assert step.output["sequence_index"] == 0
    assert len(step.output["draft_ids"]) == 2


async def test_job_result_is_pollable_through_the_service(db_session, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    user_id, person = await _setup(db_session, email="job-pollable@outreach.test")
    run = await _new_run(db_session, user_id, person.id)
    monkeypatch.setattr(draft_outreach_module, "get_llm_provider", lambda: FakeProvider(DRAFTED))

    await draft_outreach_module.draft_outreach_job({}, str(run.id), str(user_id), str(person.id), 0)

    result = await outreach_service.get_outreach_draft_run(
        db_session, user_id=user_id, person_id=person.id, run_id=run.id
    )
    assert result.status.value == "completed"
    assert len(result.drafts) == 2
