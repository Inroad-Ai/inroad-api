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
from app.goals import dispatch
from app.services import matching as matching_service
from app.services import pipeline_runs as pipeline_runs_service
from tests.goal_helpers import goal_for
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
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: pool)
    return pool


async def test_start_match_run_creates_and_enqueues(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    owner = await make_user(db_session, "start@matching.test")

    goal = await goal_for(db_session, owner)
    run = await matching_service.start_match_run(db_session, user_id=owner, goal_id=goal.id)

    assert run.status == "pending"
    assert run.goal_id == goal.id
    assert pool.enqueued == [("match_companies", (str(run.id), str(owner), str(goal.id)))]


async def test_second_click_reuses_the_active_run_not_a_new_one(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    owner = await make_user(db_session, "reuse@matching.test")

    first = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )
    second = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )

    assert first.id == second.id
    assert len(pool.enqueued) == 1


async def test_a_new_run_can_start_once_the_old_one_finished(db_session, monkeypatch):
    pool = _patch_pool(monkeypatch)
    owner = await make_user(db_session, "refire@matching.test")

    first = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )
    await pipeline_run_db.mark_finished(db_session, run_id=first.id, status="completed")

    second = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )

    assert second.id != first.id
    assert len(pool.enqueued) == 2


async def test_get_match_run_404s_for_another_users_run(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "owner@matching.test")
    other = await make_user(db_session, "other@matching.test")
    run = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )

    with pytest.raises(AppError):
        await matching_service.get_match_run(db_session, user_id=other, run_id=run.id)

    with pytest.raises(AppError):
        await matching_service.get_match_run(db_session, user_id=owner, run_id=uuid.uuid4())


async def test_get_match_run_has_no_matched_companies_before_they_are_saved(
    db_session, monkeypatch
):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "pending-read@matching.test")
    run = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )

    result = await matching_service.get_match_run(db_session, user_id=owner, run_id=run.id)

    assert result.status.value == "pending"
    assert result.matched_company_ids == []


async def test_get_match_run_reads_matched_companies_from_the_save_step(db_session, monkeypatch):
    from app.db import pipeline_step as pipeline_step_db

    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "completed-read@matching.test")
    run = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )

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
    run = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )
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
        await matching_service.get_latest_match_run(
            db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
        )

    first = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )
    await pipeline_run_db.mark_finished(db_session, run_id=first.id, status="completed")
    # One test transaction gives every row the same now(): age the first.
    first.created_at = first.created_at - timedelta(minutes=5)
    await db_session.commit()
    newest = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )
    await matching_service.start_match_run(
        db_session, user_id=other, goal_id=(await goal_for(db_session, other)).id
    )

    latest = await matching_service.get_latest_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )
    assert latest.id == newest.id


async def test_a_scan_says_what_it_checked_and_why_it_left_openings_out(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "left-out@matching.test")
    run = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )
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
        ("listings are not open where you can work", 6),
        ("job boards could not be read", 3),
        ("listings are the wrong level for your experience", 2),
        ("listings were job boards, not employers", 2),
        ("openings could not be verified", 2),
        ("company is already in your companies", 1),
        ("listing is a different kind of role", 1),
        ("opening took too long to check", 1),
    ]


async def test_failed_searches_are_explained_so_an_empty_result_does_not_read_as_no_fit(
    db_session, monkeypatch
):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "notes@matching.test")
    run = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )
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

    assert len(result.notes) == 2
    assert result.notes[0].startswith("4 of 4 web searches did not answer")
    assert "search budget" in result.notes[1]
    assert "does not mean" in result.notes[1]


async def test_the_scan_reports_which_stage_it_is_in(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "stage@matching.test")
    run = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )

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


async def _finished_run(db_session, owner, *, minutes_ago: int, status: str, saved: list[str]):
    """A finished run created `minutes_ago` minutes back (one test transaction
    gives every row the same now(), so ordering needs explicit ages)."""
    from app.db import pipeline_step as pipeline_step_db

    run = await pipeline_run_db.create_pipeline_run(
        db_session,
        user_id=owner,
        goal_id=(await goal_for(db_session, owner)).id,
        kind="company_match",
    )
    run.created_at = run.created_at - timedelta(minutes=minutes_ago)
    if saved:
        step = await pipeline_step_db.start_step(
            db_session, pipeline_run_id=run.id, step_name="save_matches"
        )
        await pipeline_step_db.finish_step(
            db_session, step_id=step.id, status="succeeded", output={"saved_company_ids": saved}
        )
    await pipeline_run_db.mark_finished(db_session, run_id=run.id, status=status)
    await db_session.commit()
    return run


async def test_the_history_lists_the_callers_runs_newest_first_with_their_results(db_session):
    owner = await make_user(db_session, "history@matching.test")
    other = await make_user(db_session, "history-other@matching.test")
    company_id = str(uuid.uuid4())
    old = await _finished_run(
        db_session, owner, minutes_ago=30, status="completed", saved=[company_id]
    )
    new = await _finished_run(db_session, owner, minutes_ago=5, status="failed", saved=[])
    await _finished_run(db_session, other, minutes_ago=1, status="completed", saved=[])

    history = await matching_service.list_match_runs(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id, limit=20
    )

    assert [item.id for item in history.items] == [new.id, old.id]
    assert history.items[1].matched_company_ids == [uuid.UUID(company_id)]
    assert history.items[1].stage == "done"
    assert history.items[0].status.value == "failed"


async def test_the_history_respects_the_limit_and_is_empty_without_runs(db_session):
    owner = await make_user(db_session, "limit@matching.test")
    assert (
        await matching_service.list_match_runs(
            db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id, limit=20
        )
    ).items == []
    for age in (3, 2, 1):
        await _finished_run(db_session, owner, minutes_ago=age, status="completed", saved=[])

    history = await matching_service.list_match_runs(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id, limit=2
    )

    assert len(history.items) == 2


async def test_a_failed_newest_run_points_at_the_last_run_that_saved_matches(db_session):
    owner = await make_user(db_session, "failed-latest@matching.test")
    saved = await _finished_run(
        db_session, owner, minutes_ago=60, status="completed", saved=[str(uuid.uuid4())]
    )
    await _finished_run(db_session, owner, minutes_ago=30, status="completed", saved=[])
    failed = await _finished_run(db_session, owner, minutes_ago=5, status="failed", saved=[])

    latest = await matching_service.get_latest_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )

    assert latest.id == failed.id
    assert latest.status.value == "failed"
    assert latest.matched_company_ids == []
    assert latest.last_with_matches == saved.id


async def test_an_empty_newest_run_with_no_earlier_matches_has_no_pointer(db_session):
    owner = await make_user(db_session, "empty-latest@matching.test")
    await _finished_run(db_session, owner, minutes_ago=30, status="completed", saved=[])
    newest = await _finished_run(db_session, owner, minutes_ago=5, status="completed", saved=[])

    latest = await matching_service.get_latest_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )

    assert (latest.id, latest.last_with_matches) == (newest.id, None)


async def test_a_newest_run_that_saved_matches_has_no_pointer(db_session):
    owner = await make_user(db_session, "full-latest@matching.test")
    await _finished_run(
        db_session, owner, minutes_ago=30, status="completed", saved=[str(uuid.uuid4())]
    )
    newest = await _finished_run(
        db_session, owner, minutes_ago=5, status="failed", saved=[str(uuid.uuid4())]
    )

    latest = await matching_service.get_latest_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )

    assert latest.id == newest.id
    assert latest.last_with_matches is None


async def test_a_running_newest_run_has_no_pointer(db_session, monkeypatch):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, "running-latest@matching.test")
    await _finished_run(
        db_session, owner, minutes_ago=30, status="completed", saved=[str(uuid.uuid4())]
    )
    running = await matching_service.start_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )

    latest = await matching_service.get_latest_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )

    assert (latest.id, latest.last_with_matches) == (running.id, None)


async def test_another_users_matches_never_become_the_pointer(db_session):
    owner = await make_user(db_session, "pointer-owner@matching.test")
    other = await make_user(db_session, "pointer-other@matching.test")
    await _finished_run(
        db_session, other, minutes_ago=30, status="completed", saved=[str(uuid.uuid4())]
    )
    await _finished_run(db_session, owner, minutes_ago=5, status="failed", saved=[])

    latest = await matching_service.get_latest_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )

    assert latest.last_with_matches is None


async def _handed_off_run(db_session, monkeypatch, email):
    _patch_pool(monkeypatch)
    owner = await make_user(db_session, email)
    goal = await goal_for(db_session, owner)
    run = await matching_service.start_match_run(db_session, user_id=owner, goal_id=goal.id)
    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    await pipeline_run_db.mark_handed_off(
        db_session, user_id=owner, run_id=run.id, to="inroad-agents"
    )
    return owner, goal, run


async def test_a_running_run_handed_to_agents_shows_their_steps(db_session, monkeypatch):
    from app.services import agents_client

    owner, goal, run = await _handed_off_run(db_session, monkeypatch, "steps@matching.test")
    step = {"label": "Finding open roles", "state": "done", "detail": "19 open roles found"}
    asked: list[tuple] = []

    async def plan_steps(*, user_id, run_id):
        asked.append((user_id, run_id))
        return [step]

    monkeypatch.setattr(agents_client, "available", lambda: True)
    monkeypatch.setattr(agents_client, "plan_steps", plan_steps)

    latest = await matching_service.get_latest_match_run(db_session, user_id=owner, goal_id=goal.id)

    assert [s.model_dump() for s in latest.steps] == [step]
    assert asked == [(owner, run.id)]


async def test_the_run_still_reads_when_agents_cannot_say_what_it_is_doing(db_session, monkeypatch):
    from app.services import agents_client

    owner, goal, _ = await _handed_off_run(db_session, monkeypatch, "nosteps@matching.test")

    async def down(*, user_id, run_id):
        raise agents_client.AGENTS_UNAVAILABLE

    monkeypatch.setattr(agents_client, "available", lambda: True)
    monkeypatch.setattr(agents_client, "plan_steps", down)

    latest = await matching_service.get_latest_match_run(db_session, user_id=owner, goal_id=goal.id)

    assert latest.steps == [] and latest.status.value == "running"
