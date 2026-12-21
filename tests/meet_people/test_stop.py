"""Stopping a running search: keep or discard, and no silent second search."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.journeys.meet_people import service as meet_service
from app.models.person import Person
from app.pipelines.meet_people.jobs import find_people as job_module
from app.pipelines.meet_people.services import stop
from tests.helpers import make_user
from tests.meet_people.fakes import FIVE, FakeSourcing, meet_goal, use_sourcing
from tests.meet_people.test_runs import queue, setup  # noqa: F401

pytestmark = pytest.mark.asyncio


class _StopsOnFirstRead(FakeSourcing):
    """Sourcing is still searching, with these people named, when the person
    presses Stop."""

    def __init__(self) -> None:
        super().__init__({0: {"status": "running", "people": [], "partial_people": FIVE}})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        response = super().__call__(request)
        if request.url.path.endswith("/cancel"):
            # Stopping ends the search with whoever it had named.
            for found in self.searches.values():
                found["people"] = FIVE
        return response


async def _start(db, monkeypatch, fake, email):
    use_sourcing(monkeypatch, fake)
    user_id = await make_user(db, email)
    goal = await meet_goal(db, user_id)
    run = await meet_service.start_run(db, user_id=user_id, goal_id=goal.id)
    return user_id, goal, run.run_id


async def _finish(db, user_id, goal, run_id):
    await job_module.find_people_job({}, str(run_id), str(user_id), str(goal.id))
    return await meet_service.get_run(db, user_id=user_id, goal_id=goal.id, run_id=run_id)


async def _names(db, user_id) -> list[str]:
    rows = await db.execute(select(Person.name).where(Person.user_id == user_id))
    return sorted(r[0] for r in rows.all())


def _press_during_the_search(monkeypatch, db, user_id, goal, run_id, *, keep):
    """Presses Stop the first time the job looks, after sourcing was started."""
    real = stop.mode
    looks = 0

    async def mode(session, **kwargs):
        nonlocal looks
        looks += 1
        if looks == 2:
            await meet_service.stop_run(
                db, user_id=user_id, goal_id=goal.id, run_id=run_id, keep=keep
            )
        return await real(session, **kwargs)

    monkeypatch.setattr(stop, "mode", mode)


async def test_stop_and_keep_saves_who_was_found(db_session, setup, monkeypatch):  # noqa: F811
    model, _ = setup
    model.checks = {"Hina Raza": {"role": "no"}}  # kept anyway: they saw this person
    fake = _StopsOnFirstRead()
    user_id, goal, run_id = await _start(db_session, monkeypatch, fake, "stop-keep@example.com")
    _press_during_the_search(monkeypatch, db_session, user_id, goal, run_id, keep=True)

    result = await _finish(db_session, user_id, goal, run_id)

    assert (result.status, result.stop, len(fake.cancelled)) == ("completed", "keep", 1)
    assert sorted(p.name for p in result.people) == sorted(p["name"] for p in FIVE)
    assert result.notes == [stop.KEPT_NOTE]
    assert len(fake.sent) == 1  # no wider round


async def test_stop_and_discard_leaves_nothing_from_this_search(
    db_session,
    setup,  # noqa: F811
    monkeypatch,  # noqa: F811
):
    fake = _StopsOnFirstRead()
    user_id, goal, run_id = await _start(db_session, monkeypatch, fake, "stop-drop@example.com")
    _press_during_the_search(monkeypatch, db_session, user_id, goal, run_id, keep=False)

    result = await _finish(db_session, user_id, goal, run_id)

    assert (result.status, result.stop, result.people) == ("completed", "discard", [])
    assert await _names(db_session, user_id) == []
    assert result.notes == [stop.DISCARDED_NOTE] and not result.no_new_people


async def test_discard_keeps_what_an_earlier_search_found(
    db_session,
    setup,  # noqa: F811
    monkeypatch,  # noqa: F811
):
    user_id, goal, first = await _start(
        db_session, monkeypatch, FakeSourcing(), "stop-old@example.com"
    )
    await _finish(db_session, user_id, goal, first)
    before = await _names(db_session, user_id)
    assert before

    fake = _StopsOnFirstRead()
    use_sourcing(monkeypatch, fake)
    second = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)
    _press_during_the_search(monkeypatch, db_session, user_id, goal, second.run_id, keep=False)
    await _finish(db_session, user_id, goal, second.run_id)

    assert await _names(db_session, user_id) == before


async def test_a_search_not_yet_picked_up_ends_at_once(
    db_session,
    setup,  # noqa: F811
    monkeypatch,  # noqa: F811
):
    fake = FakeSourcing()
    user_id, goal, run_id = await _start(db_session, monkeypatch, fake, "stop-wait@example.com")

    stopped = await meet_service.stop_run(
        db_session, user_id=user_id, goal_id=goal.id, run_id=run_id, keep=True
    )
    result = await _finish(db_session, user_id, goal, run_id)

    assert stopped.status == result.status == "completed" and fake.sent == []


async def test_stopping_a_finished_search_changes_nothing(
    db_session,
    setup,  # noqa: F811
    monkeypatch,  # noqa: F811
):
    user_id, goal, run_id = await _start(
        db_session, monkeypatch, FakeSourcing(), "stop-done@example.com"
    )
    done = await _finish(db_session, user_id, goal, run_id)

    after = await meet_service.stop_run(
        db_session, user_id=user_id, goal_id=goal.id, run_id=run_id, keep=False
    )

    assert after.stop is None and len(after.people) == len(done.people)


async def test_new_words_during_a_search_are_refused_not_dropped(
    db_session,
    setup,  # noqa: F811
    monkeypatch,  # noqa: F811
):
    user_id, goal, run_id = await _start(
        db_session, monkeypatch, FakeSourcing(), "stop-words@example.com"
    )
    same = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)
    assert same.run_id == run_id

    goal.intent = {**goal.intent, "who": "Designers not in open source"}
    await db_session.commit()
    with pytest.raises(AppError) as refused:
        await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)

    assert refused.value.code == "search_already_running"


async def test_a_search_started_with_the_goal_alone_still_reads_back(
    db_session,
    setup,  # noqa: F811
    monkeypatch,
):
    """Onboarding and Add goal start a run with no params at all."""
    from app.goals import runs as goal_runs

    use_sourcing(monkeypatch, FakeSourcing())
    user_id = await make_user(db_session, "stop-bare@example.com")
    goal = await meet_goal(db_session, user_id)
    run = await goal_runs.start_goal_run(
        db_session, user_id=user_id, goal_id=goal.id, kind="meet_people_find"
    )

    await job_module.find_people_job({}, str(run.id), str(user_id), str(goal.id))
    # A request reads with its own session, not the one the run was loaded in.
    db_session.expunge_all()
    result = await meet_service.get_run(db_session, user_id=user_id, goal_id=goal.id, run_id=run.id)
    everyone = await meet_service.get_goal_people(db_session, user_id=user_id, goal_id=goal.id)

    assert result.status == "completed" and result.intent.who == goal.intent["who"]
    assert everyone.total == len(result.people) > 0


async def test_another_user_cannot_stop_it(db_session, setup, monkeypatch):  # noqa: F811
    user_id, goal, run_id = await _start(
        db_session, monkeypatch, FakeSourcing(), "stop-mine@example.com"
    )
    other = await make_user(db_session, "stop-theirs@example.com")

    with pytest.raises(AppError):
        await meet_service.stop_run(
            db_session, user_id=other, goal_id=goal.id, run_id=run_id, keep=False
        )


class _CannotCancel(_StopsOnFirstRead):
    """A sourcing that does not have the cancel route yet."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/cancel"):
            return httpx.Response(404, json={"error": {"code": "not_found"}})
        return super().__call__(request)


async def test_keep_still_works_when_sourcing_cannot_be_told(
    db_session,
    setup,  # noqa: F811
    monkeypatch,  # noqa: F811
):
    fake = _CannotCancel()
    user_id, goal, run_id = await _start(db_session, monkeypatch, fake, "stop-old-src@example.com")
    _press_during_the_search(monkeypatch, db_session, user_id, goal, run_id, keep=True)

    result = await _finish(db_session, user_id, goal, run_id)

    assert result.status == "completed"
    assert sorted(p.name for p in result.people) == sorted(p["name"] for p in FIVE)
