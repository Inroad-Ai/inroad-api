"""The industry and place read for people on a goal's list: only from their own words, once
each, in the worker, and never in the way of the list itself."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.core.llm.base import LLMInvalidResponseError
from app.journeys.meet_people import service as meet_service
from app.models.person import Person
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.schemas.sourcing import SourcingPersonSource
from app.pipelines.meet_people.services import describe
from tests.helpers import make_user
from tests.meet_people.fakes import meet_goal, use_model

pytestmark = pytest.mark.asyncio


class Model:
    def __init__(self, people: list[dict], error: Exception | None = None) -> None:
        self.people, self.error, self.prompts = people, error, []

    async def generate_structured(self, prompt: str, schema):
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        return schema.model_validate({"people": self.people})


class Pool:
    def __init__(self) -> None:
        self.ids: list[str] = []

    async def enqueue_job(self, name: str, *args, _job_id: str) -> None:
        assert name == describe.JOB
        self.ids.append(_job_id)


def _found(name: str, org: str | None, quote: str, place: str | None = None) -> Candidate:
    source = SourcingPersonSource(
        url="https://x.example/a", kind="web", quote=quote, seen_at=datetime.now(UTC)
    )
    return Candidate(name=name, title="Founder", org=org, place=place, sources=[source])


async def _goal(db_session, *people: Candidate):
    user_id = await make_user(db_session, "meet-describe@example.com")
    goal = await meet_goal(db_session, user_id)
    await meet_db.save_found(db_session, user_id=user_id, goal_id=goal.id, people=list(people))
    await db_session.commit()
    return user_id, goal.id


async def _listed(db_session, user_id, goal_id) -> dict[str, tuple[str | None, str | None]]:
    db_session.expire_all()
    found = await meet_db.goal_people(db_session, user_id=user_id, goal_id=goal_id)
    return {p.name: (p.industry, p.location) for p, _ in found}


def _numbers(prompt: str) -> dict[str, int]:
    """Which number each organization has in the prompt."""
    rows = [line.split(". ", 1) for line in prompt.splitlines() if " | " in line and ". " in line]
    return {rest.split(" | ")[0]: int(n) for n, rest in rows if n.isdigit()}


async def test_what_the_words_show_is_kept_and_what_they_do_not_is_left_out(
    db_session, monkeypatch
):
    user_id, goal_id = await _goal(
        db_session,
        _found("Ana Volt", "Volt Grid", "Ana Volt builds batteries at Volt Grid in Berlin."),
        _found("Bo Sun", "Sunny", "Bo Sun founded Sunny.", place="Lisbon"),
        _found("Cy Fog", "Foggy", "Cy Fog founded Foggy."),
    )
    names = {"Volt Grid": "Ana Volt", "Sunny": "Bo Sun", "Foggy": "Cy Fog"}
    told = {
        "Ana Volt": {"industry": "climate and energy", "place": "Berlin"},
        # Their own place stands, whatever the model says.
        "Bo Sun": {"industry": "Climate and energy", "place": "Porto"},
        # Not on the list of industries, and a place their words never name.
        "Cy Fog": {"industry": "Weather magic", "place": "Paris"},
    }
    model = Model([])

    async def answer(prompt: str, schema):
        numbers = _numbers(prompt)
        return schema.model_validate(
            {"people": [{"n": numbers[org], **told[name]} for org, name in names.items()]}
        )

    monkeypatch.setattr(model, "generate_structured", answer)
    use_model(monkeypatch, model)

    await describe.run(db_session, user_id=user_id, goal_id=goal_id)

    assert await _listed(db_session, user_id, goal_id) == {
        "Ana Volt": ("Climate and energy", "Berlin"),
        "Bo Sun": ("Climate and energy", "Lisbon"),
        "Cy Fog": (None, None),
    }


async def test_nobody_is_read_twice(db_session, monkeypatch):
    user_id, goal_id = await _goal(db_session, _found("Cy Fog", "Foggy", "Cy Fog runs Foggy."))
    model = Model([{"n": 1, "industry": None, "place": None}])
    use_model(monkeypatch, model)

    await describe.run(db_session, user_id=user_id, goal_id=goal_id)
    await describe.run(db_session, user_id=user_id, goal_id=goal_id)

    assert len(model.prompts) == 1


async def test_a_model_that_is_down_leaves_the_list_as_it_was(db_session, monkeypatch):
    user_id, goal_id = await _goal(db_session, _found("Cy Fog", "Foggy", "Cy Fog runs Foggy."))
    use_model(monkeypatch, Model([], error=LLMInvalidResponseError("no answer")))

    await describe.run(db_session, user_id=user_id, goal_id=goal_id)

    shown = await meet_service.get_goal_people(db_session, user_id=user_id, goal_id=goal_id)
    person = shown.earlier[0].people[0]
    assert (person.name, person.industry, person.described_at) == ("Cy Fog", None, None)


async def test_opening_the_list_asks_for_the_same_people_under_one_name(db_session, monkeypatch):
    pool = Pool()
    monkeypatch.setattr(describe, "get_arq_pool", lambda: pool)
    user_id, goal_id = await _goal(db_session, _found("Cy Fog", "Foggy", "Cy Fog runs Foggy."))

    await meet_service.get_goal_people(db_session, user_id=user_id, goal_id=goal_id)
    await meet_service.get_goal_people(db_session, user_id=user_id, goal_id=goal_id)
    assert len(pool.ids) == 2 and len(set(pool.ids)) == 1

    await meet_db.save_found(
        db_session,
        user_id=user_id,
        goal_id=goal_id,
        people=[_found("Di Rain", "Rainy", "Di Rain runs Rainy.")],
    )
    await db_session.commit()
    await meet_service.get_goal_people(db_session, user_id=user_id, goal_id=goal_id)
    assert pool.ids[2] not in pool.ids[:2]

    use_model(monkeypatch, Model([{"n": 1}, {"n": 2}]))
    await describe.run(db_session, user_id=user_id, goal_id=goal_id)
    await meet_service.get_goal_people(db_session, user_id=user_id, goal_id=goal_id)
    assert len(pool.ids) == 3


async def test_someone_a_running_search_only_named_is_not_read_yet():
    named = Person(name="Di Rain", source=meet_db.SOURCE)
    scored = Person(name="Di Rain", source=meet_db.SOURCE, fit_score=70)
    read = Person(name="Di Rain", source="agents", described_at=datetime.now(UTC))

    assert [describe.waiting(p) for p in (named, scored, read)] == [False, True, False]
