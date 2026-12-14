"""Starting a long read, running it as a job, and polling it: against the real
test database, with Redis and the model replaced by fakes."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager

import pytest
from redis.exceptions import RedisError

from app.core.career_arc_errors import (
    CareerArcParseBusy,
    CareerArcRunNotFound,
    CareerArcTooLong,
)
from app.core.career_arc_limits import MAX_DOCUMENT_CHARS
from app.core.errors import AppError
from app.core.llm.base import LLMError
from app.db import pipeline_run as pipeline_run_db
from app.jobs import parse_career_arc as job_module
from app.jobs import pipeline_job
from app.services import career_arc_runs
from app.services import pipeline_runs as pipeline_runs_service
from app.utils.resume_text import UnreadableResume, UnsupportedResumeType
from tests.career_arc_builders import FakeProvider, FakeRedis, content, one_role_answer
from tests.helpers import make_user

TEXT = b"Payly checkout work, orders fell 4% to 0.2%."


@pytest.fixture
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(pipeline_runs_service, "get_arq_pool", lambda: fake)
    return fake


def _patch_session_factory(monkeypatch, db_session) -> None:
    @asynccontextmanager
    async def fake_factory():
        yield db_session

    monkeypatch.setattr(pipeline_job, "async_session_factory", fake_factory)


async def _start(db_session, redis, user_id, data=TEXT, content_type="text/plain", name="a.txt"):
    return await career_arc_runs.start_parse(
        db_session, redis, user_id=user_id, data=data, content_type=content_type, filename=name
    )


def _good_provider() -> FakeProvider:
    return FakeProvider(one_role_answer(content("Queue", outcome="Orders fell 4% to 0.2%")))


async def test_starting_a_read_creates_a_run_keeps_the_text_and_queues_the_job(db_session, redis):
    user_id = await make_user(db_session, "start-run@example.com")

    run = await _start(db_session, redis, user_id)

    assert run.kind == "career_arc_parse"
    assert run.status == "pending"
    assert redis.enqueued == [("parse_career_arc_job", (str(run.id), str(user_id)))]
    assert await career_arc_runs.read_text(redis, user_id) == TEXT.decode()


async def test_a_second_upload_while_one_is_running_is_refused(db_session, redis):
    user_id = await make_user(db_session, "busy-run@example.com")
    await _start(db_session, redis, user_id)

    with pytest.raises(CareerArcParseBusy) as exc_info:
        await _start(db_session, redis, user_id)

    assert exc_info.value.status_code == 409
    assert len(redis.enqueued) == 1


async def test_another_users_run_does_not_block_this_one(db_session, redis):
    first = await make_user(db_session, "busy-a@example.com")
    second = await make_user(db_session, "busy-b@example.com")
    await _start(db_session, redis, first)

    run = await _start(db_session, redis, second)

    assert run.user_id == second


async def test_a_document_over_the_character_limit_is_refused_before_anything_is_stored(
    db_session, redis
):
    user_id = await make_user(db_session, "toolong-run@example.com")

    with pytest.raises(CareerArcTooLong) as exc_info:
        await _start(db_session, redis, user_id, data=b"a" * (MAX_DOCUMENT_CHARS + 1))

    assert exc_info.value.details["limit"] == MAX_DOCUMENT_CHARS
    assert redis.values == {} and redis.enqueued == []
    assert (
        await pipeline_run_db.find_active_run(
            db_session, user_id=user_id, goal_id=None, kind="career_arc_parse"
        )
        is None
    )


async def test_a_file_that_cannot_be_read_creates_no_run(db_session, redis):
    user_id = await make_user(db_session, "unreadable-run@example.com")

    with pytest.raises(UnreadableResume):
        await _start(db_session, redis, user_id, data=b"ab\x00cd")
    with pytest.raises(UnsupportedResumeType):
        await _start(db_session, redis, user_id, content_type="application/zip", name="a.zip")

    assert redis.values == {} and redis.enqueued == []


async def test_when_the_queue_is_down_the_text_is_removed_and_the_run_is_failed(
    db_session, monkeypatch
):
    user_id = await make_user(db_session, "queue-down@example.com")
    fake = FakeRedis()

    async def down(function, *args):
        raise RedisError("down")

    fake.enqueue_job = down
    monkeypatch.setattr(pipeline_runs_service, "get_arq_pool", lambda: fake)

    with pytest.raises(AppError) as exc_info:
        await _start(db_session, fake, user_id)

    assert exc_info.value.code == "queue_unavailable"
    assert fake.values == {}
    assert (
        await pipeline_run_db.find_active_run(
            db_session, user_id=user_id, goal_id=None, kind="career_arc_parse"
        )
        is None
    )


async def test_the_job_reads_the_text_stores_the_result_and_clears_the_text(
    db_session, redis, monkeypatch
):
    user_id = await make_user(db_session, "job-ok@example.com")
    run = await _start(db_session, redis, user_id)
    _patch_session_factory(monkeypatch, db_session)
    monkeypatch.setattr(job_module, "get_resume_parse_llm_provider", _good_provider)

    await job_module.parse_career_arc_job({"redis": redis}, str(run.id), str(user_id))

    view = await career_arc_runs.get_run(db_session, redis, user_id=user_id, run_id=run.id)
    assert view.status == "completed"
    assert view.result.document.roles[0].stories[0].title == "Queue"
    assert (view.stage, view.done, view.total) == ("checking", 1, 1)
    assert await career_arc_runs.read_text(redis, user_id) is None


async def test_a_model_failure_fails_the_run_and_still_clears_the_text(
    db_session, redis, monkeypatch
):
    user_id = await make_user(db_session, "job-fail@example.com")
    run = await _start(db_session, redis, user_id)
    _patch_session_factory(monkeypatch, db_session)
    monkeypatch.setattr(
        job_module, "get_resume_parse_llm_provider", lambda: FakeProvider(LLMError("x"))
    )

    with pytest.raises(AppError):
        await job_module.parse_career_arc_job({"redis": redis}, str(run.id), str(user_id))

    view = await career_arc_runs.get_run(db_session, redis, user_id=user_id, run_id=run.id)
    assert view.status == "failed"
    assert view.error_code == "career_arc_ai_unavailable"
    assert view.result is None
    assert await career_arc_runs.read_text(redis, user_id) is None


async def test_a_document_with_no_experiences_fails_with_its_own_message(
    db_session, redis, monkeypatch
):
    user_id = await make_user(db_session, "job-empty@example.com")
    run = await _start(db_session, redis, user_id, data=b"A recipe for soup")
    _patch_session_factory(monkeypatch, db_session)
    from app.schemas.career_arc import CareerArcExtraction

    monkeypatch.setattr(
        job_module, "get_resume_parse_llm_provider", lambda: FakeProvider(CareerArcExtraction())
    )

    with pytest.raises(AppError):
        await job_module.parse_career_arc_job({"redis": redis}, str(run.id), str(user_id))

    view = await career_arc_runs.get_run(db_session, redis, user_id=user_id, run_id=run.id)
    assert view.error_code == "career_arc_not_found"
    assert "couldn't find any experiences" in view.error


async def test_a_job_whose_text_has_expired_fails_cleanly(db_session, redis, monkeypatch):
    user_id = await make_user(db_session, "job-expired@example.com")
    run = await _start(db_session, redis, user_id)
    await career_arc_runs.clear_text(redis, user_id)
    _patch_session_factory(monkeypatch, db_session)

    with pytest.raises(AppError):
        await job_module.parse_career_arc_job({"redis": redis}, str(run.id), str(user_id))

    view = await career_arc_runs.get_run(db_session, redis, user_id=user_id, run_id=run.id)
    assert view.error_code == "career_arc_input_expired"


async def test_a_retried_job_does_not_read_the_document_twice(db_session, redis, monkeypatch):
    user_id = await make_user(db_session, "job-retry@example.com")
    run = await _start(db_session, redis, user_id)
    _patch_session_factory(monkeypatch, db_session)
    provider = _good_provider()
    monkeypatch.setattr(job_module, "get_resume_parse_llm_provider", lambda: provider)

    await job_module.parse_career_arc_job({"redis": redis}, str(run.id), str(user_id))
    await job_module.parse_career_arc_job({"redis": redis}, str(run.id), str(user_id))

    assert len(provider.prompts) == 1


async def test_polling_shows_progress_while_the_run_is_going(db_session, redis):
    user_id = await make_user(db_session, "poll@example.com")
    run = await _start(db_session, redis, user_id)
    await career_arc_runs.set_progress(redis, run.id, "extracting", 3, 16)

    view = await career_arc_runs.get_run(db_session, redis, user_id=user_id, run_id=run.id)

    assert (view.status, view.stage, view.done, view.total) == ("pending", "extracting", 3, 16)
    assert view.result is None


async def test_a_finished_run_whose_result_expired_reads_as_failed(db_session, redis):
    user_id = await make_user(db_session, "poll-expired@example.com")
    run = await _start(db_session, redis, user_id)
    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    await pipeline_run_db.mark_finished(db_session, run_id=run.id, status="completed")

    view = await career_arc_runs.get_run(db_session, redis, user_id=user_id, run_id=run.id)

    assert view.status == "failed"
    assert view.error_code == "career_arc_result_expired"


async def test_nobody_can_poll_someone_elses_run(db_session, redis):
    owner = await make_user(db_session, "poll-owner@example.com")
    other = await make_user(db_session, "poll-other@example.com")
    run = await _start(db_session, redis, owner)

    with pytest.raises(CareerArcRunNotFound):
        await career_arc_runs.get_run(db_session, redis, user_id=other, run_id=run.id)


async def test_a_run_of_another_kind_is_not_a_career_arc_run(db_session, redis):
    user_id = await make_user(db_session, "poll-kind@example.com")
    other_run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user_id, goal_id=None, kind="company_match"
    )

    with pytest.raises(CareerArcRunNotFound):
        await career_arc_runs.get_run(db_session, redis, user_id=user_id, run_id=other_run.id)


async def test_the_stored_result_is_plain_json(db_session, redis, monkeypatch):
    user_id = await make_user(db_session, "json-result@example.com")
    run = await _start(db_session, redis, user_id)
    _patch_session_factory(monkeypatch, db_session)
    monkeypatch.setattr(job_module, "get_resume_parse_llm_provider", _good_provider)

    await job_module.parse_career_arc_job({"redis": redis}, str(run.id), str(user_id))

    stored = next(v for k, v in redis.values.items() if k.endswith(":result"))
    assert json.loads(stored)["document"]["roles"][0]["stories"][0]["title"] == "Queue"
