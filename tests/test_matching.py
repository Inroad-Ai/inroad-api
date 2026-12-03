"""services/matching.py against the real test database. The arq pool is
mocked at its own boundary (get_arq_pool), same reasoning as every other
external-service test in this suite - what's under test is the run
creation/reuse/read logic, not arq's own enqueue mechanics."""

from __future__ import annotations

import uuid

import pytest

from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.services import matching as matching_service
from app.services import pipeline_runs as pipeline_runs_service
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio


class FakePool:
    def __init__(self) -> None:
        self.enqueued: list[tuple[str, tuple]] = []

    async def enqueue_job(self, function: str, *args, _job_id: str) -> None:
        self.enqueued.append((function, args))


def _patch_pool(monkeypatch) -> FakePool:
    pool = FakePool()
    monkeypatch.setattr(pipeline_runs_service, "get_arq_pool", lambda: pool)
    return pool


async def test_start_match_run_creates_and_enqueues(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    owner = await make_user(db_session, "start@matching.test")

    run = await matching_service.start_match_run(db_session, user_id=owner)

    assert run.status == "pending"
    assert pool.enqueued == [("match_companies", (str(run.id), str(owner)))]


async def test_second_click_reuses_the_active_run_not_a_new_one(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    owner = await make_user(db_session, "reuse@matching.test")

    first = await matching_service.start_match_run(db_session, user_id=owner)
    second = await matching_service.start_match_run(db_session, user_id=owner)

    assert first.id == second.id
    assert len(pool.enqueued) == 1


async def test_a_new_run_can_start_once_the_old_one_finished(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    owner = await make_user(db_session, "refire@matching.test")

    first = await matching_service.start_match_run(db_session, user_id=owner)
    await pipeline_run_db.mark_finished(db_session, run_id=first.id, status="completed")

    second = await matching_service.start_match_run(db_session, user_id=owner)

    assert second.id != first.id
    assert len(pool.enqueued) == 2


async def test_get_match_run_404s_for_another_users_run(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "owner@matching.test")
    other = await make_user(db_session, "other@matching.test")
    run = await matching_service.start_match_run(db_session, user_id=owner)

    with pytest.raises(AppError):
        await matching_service.get_match_run(db_session, user_id=other, run_id=run.id)

    with pytest.raises(AppError):
        await matching_service.get_match_run(db_session, user_id=owner, run_id=uuid.uuid4())


async def test_get_match_run_has_no_matched_companies_until_completed(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "pending-read@matching.test")
    run = await matching_service.start_match_run(db_session, user_id=owner)

    result = await matching_service.get_match_run(db_session, user_id=owner, run_id=run.id)

    assert result.status.value == "pending"
    assert result.matched_company_ids == []


async def test_get_match_run_reads_matched_companies_from_the_save_step(db_session, monkeypatch):
    from app.db import pipeline_step as pipeline_step_db

    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "completed-read@matching.test")
    run = await matching_service.start_match_run(db_session, user_id=owner)

    company_id = str(uuid.uuid4())
    step = await pipeline_step_db.start_step(
        db_session, pipeline_run_id=run.id, step_name="save_matches"
    )
    await pipeline_step_db.finish_step(
        db_session, step_id=step.id, status="succeeded", output={"saved_company_ids": [company_id]}
    )
    await pipeline_run_db.mark_finished(db_session, run_id=run.id, status="completed")

    result = await matching_service.get_match_run(db_session, user_id=owner, run_id=run.id)

    assert result.status.value == "completed"
    assert result.matched_company_ids == [uuid.UUID(company_id)]
