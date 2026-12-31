"""Scoring in up to three calls side by side: who is asked where, that the result
never depends on which call ends first, and what a call that fails costs."""

from __future__ import annotations

import asyncio
from collections import Counter
from itertools import permutations
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.llm.base import LLMInvalidResponseError
from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.pipelines.meet_people.graph import score as score_node
from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.schemas.sourcing import SourcingPlan
from app.pipelines.meet_people.services import preview, scoring
from app.pipelines.meet_people.services.common_ground import ProfileFacts
from tests.career_arc_builders import FakeRedis
from tests.meet_people.fakes import FakeModel, use_model

pytestmark = pytest.mark.asyncio

INTENT = MeetPeopleIntent(who="Product managers", where=["Karachi"])
PLAN = SourcingPlan(roles=["Product Manager"])
ME = ProfileFacts(summary="I run cloud infrastructure.")
CLOUD = {
    "kind": "same_problem",
    "yours": "cloud infrastructure",
    "theirs": "cloud infrastructure",
    "text": "You both work on cloud infrastructure.",
}


def crowd(count: int, **values) -> list[Candidate]:
    return [
        Candidate(
            name=f"Person{i:02d} Example",
            title="Product Manager",
            place="Karachi",
            sources=[
                {
                    "url": f"https://example.com/{i}",
                    "kind": "article",
                    "quote": f"Launch number{i:02d} with cloud infrastructure.",
                }
            ],
            **values,
        )
        for i in range(1, count + 1)
    ]


class Slow(FakeModel):
    """Each call ends in the given turn. Calls that hold a name in `broken` fail,
    and people in `shares` get the same reason to meet."""

    def __init__(self, turns=(0, 1, 2), broken=(), shares=(), **values) -> None:
        super().__init__(**values)
        self.turns, self.broken, self.shares = list(turns), broken, shares
        self.started = self.running = self.most = self.ended = 0
        self.finished = asyncio.Condition()

    async def generate_structured(self, prompt: str, schema):
        turn = self.turns[self.started]
        self.started += 1
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            await asyncio.sleep(0)
            answer = await super().generate_structured(prompt, schema)
            async with self.finished:
                await self.finished.wait_for(lambda: self.ended >= turn)
        finally:
            self.running -= 1
        # The next call may only end once this one's answer was taken in.
        asyncio.get_running_loop().call_later(0.01, lambda: asyncio.ensure_future(self._next()))
        if any(name in prompt for name in self.broken):
            raise LLMInvalidResponseError("not JSON")
        asked = _names(prompt)
        for one in answer.people:
            if asked[one.n - 1] in self.shares:
                one.common_ground = [dict(CLOUD)]
        return answer

    async def _next(self) -> None:
        async with self.finished:
            self.ended += 1
            self.finished.notify_all()


def _names(prompt: str) -> list[str]:
    lines = [line.partition(". ") for line in prompt.splitlines()]
    return [r.split(" | ")[0] for head, _, r in lines if head.isdigit() and " | " in r]


async def _score(model, people, **values):
    removed, notes = Counter(), []
    async with asyncio.timeout(5):
        kept = await scoring.score(model, INTENT, people, PLAN, removed, notes, **values)
    return kept, removed, notes


@pytest.mark.parametrize(
    ("count", "sizes"),
    [(1, [1]), (9, [9]), (10, [5, 5]), (18, [9, 9]), (19, [7, 6, 6]), (25, [9, 8, 8])],
)
async def test_people_are_split_evenly_and_each_is_asked_about_once(count, sizes):
    model = Slow(turns=[0, 0, 0])

    kept, _, notes = await _score(model, crowd(count))

    asked = [_names(p) for p in model.prompts]
    assert [len(names) for names in asked] == sizes
    assert sorted(n for names in asked for n in names) == sorted(p.name for p in kept)
    assert model.most == len(sizes)
    assert notes == []


async def test_nobody_found_asks_nothing():
    model = Slow()

    assert await _score(model, []) == ([], Counter({"low_fit": 0}), [])
    assert model.prompts == []


async def test_each_answer_goes_to_its_own_person():
    kept, _, _ = await _score(Slow(checks={"Person14 Example": {"role": "no"}}), crowd(25))

    assert len(kept) == 24 and "Person14 Example" not in {p.name for p in kept}
    assert all(f"number{p.name[6:8]}" in p.why for p in kept)


@pytest.mark.parametrize("turns", list(permutations(range(3))))
async def test_the_order_the_calls_end_in_changes_nothing(turns):
    # Three in the first call, one in the second: together too many for a real reason.
    shares = [f"Person{i:02d} Example" for i in (1, 2, 3, 12)]
    model = Slow(turns=turns, shares=shares, checks={"Person20 Example": {"place": "no"}})

    kept, removed, _ = await _score(model, crowd(25), me=ME)

    assert [p.name for p in kept] == [
        f"Person{i:02d} Example" for i in [*range(1, 20), *range(21, 26), 20]
    ]
    assert all(p.common_ground == [] for p in kept)
    assert {p.fit for p in kept[:-1]} == {scoring.FIT_WITHOUT_REASON_CAP}
    assert removed["low_fit"] == 0


async def test_a_reason_given_twice_in_all_stays():
    model = Slow(shares=["Person01 Example", "Person12 Example"])

    kept, _, _ = await _score(model, crowd(25), me=ME)

    assert [p.name for p in kept if p.common_ground] == ["Person01 Example", "Person12 Example"]
    assert [p.fit for p in kept[:2]] == [100, 100]


async def test_a_call_that_fails_costs_only_its_own_people():
    people = crowd(25)
    model = Slow(broken=["Person12 Example"], checks={p.name: {"place": "partial"} for p in people})

    kept, _, notes = await _score(model, people)

    by_code = {p.name for p in kept if p.fit == 100}
    assert by_code == {f"Person{i:02d} Example" for i in range(10, 18)}
    assert len(kept) == 25
    assert notes == [scoring.PARTLY_FALLBACK_NOTE]


async def test_when_every_call_fails_it_is_said_once():
    model = Slow(error=LLMInvalidResponseError("not JSON"))

    kept, _, notes = await _score(model, crowd(25))

    assert len(kept) == 25
    assert notes == [scoring.FALLBACK_NOTE]


async def test_finished_calls_are_shown_before_the_last_one_ends():
    told: list[tuple[list[str], list[str]]] = []

    async def on_checked(kept, waiting) -> None:
        told.append(([p.name for p in kept], [p.name for p in waiting]))

    checks = {
        "Person02 Example": {"role": "no"},
    }
    kept, _, _ = await _score(Slow(checks=checks), crowd(25), on_checked=on_checked)

    assert len(told) == 2
    first, waiting = told[0]
    assert "Person02 Example" not in first + waiting
    assert set(first) <= {p.name for p in kept}
    assert len(first) + len(waiting) == 24
    assert len(told[1][0]) > len(first)


async def test_closest_people_are_still_waiting_until_the_end():
    told = []

    async def on_checked(kept, waiting) -> None:
        told.append((kept, len(waiting)))

    checks = {p.name: {"role": "partial", "place": "partial"} for p in crowd(25)}
    checks["Person25 Example"] = {"role": "no"}
    kept, removed, notes = await _score(Slow(checks=checks), crowd(25), on_checked=on_checked)

    assert told == [([], 25), ([], 25)]
    assert len(kept) == scoring.MAX_CLOSEST and notes == [scoring.CLOSEST_NOTE]
    assert removed["low_fit"] == 20


async def test_a_small_search_tells_nothing_early():
    async def on_checked(kept, waiting) -> None:
        raise AssertionError("one call has nothing to show before its end")

    kept, _, _ = await _score(Slow(), crowd(9), on_checked=on_checked)

    assert len(kept) == 9


async def test_leaving_stops_the_calls_still_running():
    model = Slow(turns=[9, 9, 9])
    task = asyncio.create_task(scoring.score(model, INTENT, crowd(25), PLAN, Counter(), []))
    while model.running < 3:
        await asyncio.sleep(0)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert model.running == 0


async def test_the_page_sees_who_is_checked_while_others_wait(db_session, monkeypatch):
    use_model(monkeypatch, Slow())
    seen = []
    store = preview.store

    async def keep(redis, run_id, people) -> None:
        seen.append([p.checked for p in people])
        await store(redis, run_id, people)

    monkeypatch.setattr(preview, "store", keep)
    state = SimpleNamespace(
        people=crowd(25), stop=None, removed={}, notes=[], missed=[], db=db_session,
        user_id=uuid4(), goal_id=uuid4(), pipeline_run_id=uuid4(), intent=INTENT, plan=PLAN,
        redis=FakeRedis(),
    )  # fmt: skip

    result = await score_node.score.__wrapped__(state)

    assert [sum(checked) for checked in seen] == [9, 17, 25]
    assert [len(checked) for checked in seen] == [25, 25, 25]
    assert seen[0] == [True] * 9 + [False] * 16
    assert len(result["people"]) == 25
    shown = await preview.read(state.redis, state.pipeline_run_id)
    assert all(p.checked for p in shown)
