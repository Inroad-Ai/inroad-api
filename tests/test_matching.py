"""services/matching.py against the real test database. The arq pool is
mocked at its own boundary (get_arq_pool), same reasoning as every other
external-service test in this suite - what's under test is the run
creation/reuse/read logic, not arq's own enqueue mechanics."""

from __future__ import annotations

import uuid
from datetime import timedelta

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

    async def enqueue_job(self, function: str, *args) -> None:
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


async def test_get_match_run_has_no_matched_companies_before_they_are_saved(
    db_session, monkeypatch
):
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


async def test_matches_show_while_their_research_is_still_running(db_session, monkeypatch):
    from app.db import pipeline_step as pipeline_step_db

    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "running-read@matching.test")
    run = await matching_service.start_match_run(db_session, user_id=owner)
    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    first, second = str(uuid.uuid4()), str(uuid.uuid4())

    async def step(name, output):
        row = await pipeline_step_db.start_step(db_session, pipeline_run_id=run.id, step_name=name)
        await pipeline_step_db.finish_step(
            db_session, step_id=row.id, status="succeeded", output=output
        )

    await step("save_matches", {"saved_company_ids": [first, second]})
    await step("research_candidate", {"researched_company_ids": [second]})

    result = await matching_service.get_match_run(db_session, user_id=owner, run_id=run.id)

    assert result.status.value == "running"
    assert result.matched_company_ids == [uuid.UUID(first), uuid.UUID(second)]
    assert result.researched_company_ids == [uuid.UUID(second)]


async def test_the_latest_match_run_is_the_callers_newest(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "latest@matching.test")
    other = await make_user(db_session, "latest-other@matching.test")
    with pytest.raises(AppError):
        await matching_service.get_latest_match_run(db_session, user_id=owner)

    first = await matching_service.start_match_run(db_session, user_id=owner)
    await pipeline_run_db.mark_finished(db_session, run_id=first.id, status="completed")
    # One test transaction gives every row the same now(): age the first.
    first.created_at = first.created_at - timedelta(minutes=5)
    await db_session.commit()
    newest = await matching_service.start_match_run(db_session, user_id=owner)
    await matching_service.start_match_run(db_session, user_id=other)

    latest = await matching_service.get_latest_match_run(db_session, user_id=owner)
    assert latest.id == newest.id


async def test_a_scan_says_what_it_checked_and_why_it_left_openings_out(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "left-out@matching.test")
    run = await matching_service.start_match_run(db_session, user_id=owner)
    step = await matching_service.start_pipeline_step(
        db_session, pipeline_run_id=run.id, step_name="discover_candidates"
    )
    await matching_service.finish_pipeline_step(
        db_session,
        step_id=step.id,
        status="succeeded",
        output={
            "candidates": [],
            "rejected": {
                "fit.location": 6,
                "fit.staff-level role": 1,
                "fit.senior role": 1,
                "fit.mobile role": 1,
                "sourcing.aggregator": 2,
                "sourcing.board_unreadable": 3,
                "sourcing.proof_timeout": 1,
                "sourcing.unproven": 2,
                "already_saved": 1,
            },
        },
    )

    result = await matching_service.get_match_run(db_session, user_id=owner, run_id=run.id)

    assert result.checked == 18
    assert [(item.reason, item.count) for item in result.left_out] == [
        ("not open where you can work", 6),
        ("its job board could not be read", 3),
        ("could not be verified as a real opening", 2),
        ("job board listings, not employers", 2),
        ("wrong level for your experience", 2),
        ("a different kind of role", 1),
        ("already in your companies", 1),
        ("took too long to check", 1),
    ]


async def test_failed_searches_are_explained_so_an_empty_result_does_not_read_as_no_fit(
    db_session, monkeypatch
):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "notes@matching.test")
    run = await matching_service.start_match_run(db_session, user_id=owner)
    step = await matching_service.start_pipeline_step(
        db_session, pipeline_run_id=run.id, step_name="discover_candidates"
    )
    await matching_service.finish_pipeline_step(
        db_session,
        step_id=step.id,
        status="succeeded",
        output={
            "candidates": [],
            "rejected": {"fit.location": 6},
            "search_warnings": ["4 of 4 searches failed", "search budget spent before it ended"],
        },
    )

    result = await matching_service.get_match_run(db_session, user_id=owner, run_id=run.id)

    assert result.notes == [
        "4 of 4 web searches did not answer, so this list may be missing companies. "
        "Try again in a few minutes."
    ]


async def test_the_scan_reports_which_stage_it_is_in(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "stage@matching.test")
    run = await matching_service.start_match_run(db_session, user_id=owner)

    searching = await matching_service.get_match_run(db_session, user_id=owner, run_id=run.id)
    assert searching.stage == "searching"

    discover = await matching_service.start_pipeline_step(
        db_session, pipeline_run_id=run.id, step_name="discover_candidates"
    )
    await matching_service.finish_pipeline_step(
        db_session, step_id=discover.id, status="succeeded", output={"candidates": []}
    )
    ranking = await matching_service.get_match_run(db_session, user_id=owner, run_id=run.id)
    assert ranking.stage == "ranking"

    save = await matching_service.start_pipeline_step(
        db_session, pipeline_run_id=run.id, step_name="save_matches"
    )
    await matching_service.finish_pipeline_step(
        db_session,
        step_id=save.id,
        status="succeeded",
        output={"saved_company_ids": [str(uuid.uuid4())]},
    )
    researching = await matching_service.get_match_run(db_session, user_id=owner, run_id=run.id)
    assert researching.stage == "researching"

    await pipeline_run_db.mark_finished(db_session, run_id=run.id, status="completed")
    done = await matching_service.get_match_run(db_session, user_id=owner, run_id=run.id)
    assert done.stage == "done"
