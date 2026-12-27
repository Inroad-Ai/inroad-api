"""What a running search shows: first scores from code, counts that only grow,
and the run as server-sent events."""

from __future__ import annotations

import json
from uuid import uuid4

import anyio

from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.pipelines.meet_people.schemas.meet import MeetPeopleRun
from app.pipelines.meet_people.schemas.sourcing import SourcingFoundPerson, SourcingPlan
from app.pipelines.meet_people.services import live, preview, progress
from app.pipelines.meet_people.services.common_ground import ProfileFacts
from app.pipelines.meet_people.services.gates import Known
from tests.career_arc_builders import FakeRedis
from tests.meet_people.fakes import INTENT, PLAN, person


def _found(name: str, **extra) -> SourcingFoundPerson:
    return SourcingFoundPerson.model_validate(person(name, **extra))


def test_early_people_are_scored_by_code_and_the_best_come_first():
    shown = preview.build(
        [],
        [_found("Bilal Ahmed", title="Cook", place="Oslo"), _found("Ayesha Khan")],
        intent=MeetPeopleIntent.model_validate(INTENT),
        plan=SourcingPlan.model_validate(PLAN),
        me=ProfileFacts(location="Karachi"),
    )

    assert [p.name for p in shown] == ["Ayesha Khan", "Bilal Ahmed"]
    assert shown[0].fit > shown[1].fit
    assert shown[0].shared == "You and Ayesha are both in Karachi."
    assert shown[1].shared is None


def test_people_turned_down_or_left_out_by_title_are_not_shown_early():
    shown = preview.build(
        [],
        [_found("Ayesha Khan"), _found("Bilal Ahmed", title="Investor"), _found("Sara Malik")],
        known=[Known(name="Ayesha Khan", status="dismissed")],
        leave_out_titles=["Investors"],
    )

    assert [p.name for p in shown] == ["Sara Malik"]


async def test_counts_of_a_wider_round_go_on_from_the_earlier_ones():
    redis, run_id = FakeRedis(), uuid4()
    events = [
        {"stage": "search", "state": "done", "label": "s", "counts": {"searches": 2}},
        {"stage": "pages", "state": "started", "label": "p", "counts": {"pages_read": 3}},
    ]

    await progress.store(redis, run_id, events, {"searches": 6, "pages_read": 9})
    steps = await progress.read(redis, run_id)

    assert progress.totals(steps, "searches") == 8
    assert progress.totals(steps, "pages_read") == 12


async def _events(first: MeetPeopleRun, later: list) -> list[str]:
    async def read() -> MeetPeopleRun:
        answer = later.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return [e async for e in live.follow(first, read, poll=0, keep_alive=60)]


async def test_the_stream_sends_each_change_once_and_ends_with_the_run():
    run_id = uuid4()
    going = MeetPeopleRun(run_id=run_id, status="running")
    done = MeetPeopleRun(run_id=run_id, status="completed")

    events = await _events(going, [going, going, done])

    sent = [json.loads(e.removeprefix("data: "))["status"] for e in events]
    assert sent == ["running", "completed"]


async def test_leaving_the_stream_lets_the_read_in_flight_finish():
    going = MeetPeopleRun(run_id=uuid4(), status="running")
    started, finished = anyio.Event(), False

    async def read():
        nonlocal finished
        started.set()
        await anyio.sleep(0.05)
        finished = True
        return going

    async def watch():
        async for _ in live.follow(going, read, poll=0, keep_alive=60):
            pass

    async with anyio.create_task_group() as group:
        group.start_soon(watch)
        await started.wait()
        group.cancel_scope.cancel()

    assert finished


async def test_a_read_that_fails_ends_the_stream_quietly():
    going = MeetPeopleRun(run_id=uuid4(), status="running")

    assert len(await _events(going, [RuntimeError("database is down")])) == 1
