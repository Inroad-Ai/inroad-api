"""Refine options: only variations of the goal get through."""

from __future__ import annotations

import pytest

from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.services import refine
from app.pipelines.meet_people.services.refine import Suggested, Suggestions
from tests.meet_people.fakes import FakeModel

AYESHA = Candidate(name="Ayesha Khan", title="Product Manager", org="Payfast", place="Karachi")
INTENT = MeetPeopleIntent(who="Product leaders who mentor", why="Advice", where=["London"])


def _answer(*items: tuple[str, str, list[str]]) -> Suggestions:
    return Suggestions(options=[Suggested(label=a, who=b, where=c) for a, b, c in items])


def test_options_that_repeat_the_goal_or_each_other_are_dropped():
    answer = _answer(
        ("Same again", "product leaders who mentor", ["london"]),
        ("In Berlin", "Product leaders who mentor", ["Berlin"]),
        ("In Berlin again", "Product leaders who mentor", ["BERLIN"]),
        ("Startups only", "Product leaders at startups who mentor", ["London"]),
    )

    options = refine.checked_options(INTENT, answer)

    assert [o.label for o in options] == ["Same people in Berlin", "Startups only"]


def test_blank_options_are_dropped_and_the_rest_are_cut_to_size():
    answer = _answer(
        ("", "Someone", []),
        ("No who", "", []),
        ("x" * 200, "y" * 500, []),
    )

    (option,) = refine.checked_options(INTENT, answer)

    assert len(option.label) == refine.MAX_LABEL and len(option.who) == refine.MAX_WHO


def test_at_most_four_options_are_kept():
    answer = _answer(*[(f"Option {n}", f"Product leaders {n}", []) for n in range(9)])

    assert len(refine.checked_options(INTENT, answer)) == refine.MAX_OPTIONS


@pytest.mark.asyncio
async def test_no_model_or_a_failing_model_gives_no_options():
    people = [AYESHA]

    assert await refine.suggest(None, INTENT, people) == []
    assert await refine.suggest(FakeModel(error=RuntimeError("down")), INTENT, people) == []
    assert await refine.suggest(FakeModel(options=[{"label": "A", "who": "B"}]), INTENT, []) == []


@pytest.mark.asyncio
async def test_the_prompt_carries_the_goal_and_the_people_found():
    model = FakeModel(
        options=[{"label": "In Berlin", "who": "Product leaders", "where": ["Berlin"]}]
    )

    options = await refine.suggest(model, INTENT, [AYESHA])

    assert [o.label for o in options] == ["In Berlin"]
    assert "Product leaders who mentor" in model.prompts[0] and "London" in model.prompts[0]


def test_anywhere_is_not_a_place():
    answer = _answer(("Same, anywhere", INTENT.who, ["Anywhere"]))

    (option,) = refine.checked_options(INTENT, answer)

    assert option.where == [] and option.label == "Same people, any place"


def test_a_places_only_change_is_labelled_by_the_code():
    answer = _answer(
        ("People with product title nearby", "Product leaders who mentor", ["Austria", "France"]),
        ("Senior ones", "Senior product leaders who mentor", ["London"]),
    )

    options = refine.checked_options(INTENT, answer)

    assert [o.label for o in options] == ["Same people in Austria, France", "Senior ones"]


def test_an_option_that_changes_who_keeps_the_users_places():
    answer = _answer(("Seniors", "Senior product leaders who mentor", ["Berlin", "Google"]))

    (option,) = refine.checked_options(INTENT, answer)

    assert option.where == ["London"] and option.who == "Senior product leaders who mentor"


def test_the_cut_to_size_test_still_cuts_places_when_only_the_places_change():
    answer = _answer(("Places", INTENT.who, ["a", "b", "c", "d", "e"]))

    (option,) = refine.checked_options(INTENT, answer)

    assert len(option.where) == refine.MAX_WHERE
