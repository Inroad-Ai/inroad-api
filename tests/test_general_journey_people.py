"""The people part of a general goal: the meet people search with words agents wrote for it,
so its people are scored, get an email looked up and can be drafted to, like anyone met.
A message on such a goal always waits for the person."""

from __future__ import annotations

import random
from uuid import UUID

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.goals import runs as goal_runs
from app.goals import service as goals_service
from app.goals.schemas import GoalCreate, GoalUpdate
from app.journeys.meet_people import service as meet_service
from app.models.company import Company
from app.models.goal import Goal
from app.models.person import Person
from app.models.profile import Profile
from app.outreach_auto import service as auto_service
from app.pipelines.meet_people.services import agent_stage
from app.schemas.settings import SendingMode
from app.services import agent_results, agent_sending, outreach_meet
from app.services import settings as settings_service
from tests import test_agent_journeys as journeys
from tests import test_outreach_auto as auto
from tests.helpers import make_user
from tests.meet_people.fakes import (
    FakeModel,
    FakeSourcing,
    meet_goal,
    use_model,
    use_sessions,
    use_sourcing,
)

caps, client, cap_for, queue = journeys.caps, journeys.client, journeys.cap_for, journeys.queue

WORDS = {
    "who": "product managers at fintech companies",
    "why": "They buy design work",
    "where": ["London"],
}


async def _general(db, user):
    return await goals_service.create_goal(
        db,
        user_id=user,
        body=GoalCreate(
            journey="general",
            title="Find freelance clients",
            intent={"what": "Find clients for my illustration work", "kind": "Freelance clients"},
        ),
    )


def _person(goal: Goal, name: str, **fields) -> Person:
    base = {"source": "agents", "role_category": "other", "dedup_key": name}
    return Person(user_id=goal.user_id, goal_id=goal.id, name=name, **base, **fields)


def _runs(user, goal) -> str:
    return f"/internal/v1/users/{user}/goals/{goal.id}/meet-people/runs"


async def test_agents_searches_for_the_people_a_general_goal_needs(
    client, db_session, queue, monkeypatch
):
    use_sessions(monkeypatch, db_session)
    use_model(monkeypatch, FakeModel())
    use_sourcing(monkeypatch, FakeSourcing())
    monkeypatch.setattr(
        "app.services.connectors.enrichment.resolve_credentials", journeys._no_credentials
    )
    user = await make_user(db_session, "general-people@journeys.test")
    goal = await _general(db_session, user)
    cap = await cap_for(user)

    opened = await client.post(_runs(user, goal), json=WORDS, headers=cap)
    assert opened.status_code == 201, opened.text
    run_id = UUID(opened.json()["run_id"])
    await agent_stage.run_stage(db_session, None, user_id=user, run_id=run_id)

    run = await pipeline_run_db.get_pipeline_run(db_session, user_id=user, run_id=run_id)
    assert run.params["intent"]["who"] == WORDS["who"]
    status = (await client.get(f"{_runs(user, goal)}/{run_id}/stages/search", headers=cap)).json()
    people = list(await db_session.scalars(select(Person).where(Person.goal_id == goal.id)))
    assert status["counts"]["people"] == len(people) > 0
    assert status["counts"]["with_email"] == sum(p.email is not None for p in people)
    assert all(p.fit_score is not None for p in people)
    results = (
        await client.get(f"/internal/v1/users/{user}/goals/{goal.id}/results", headers=cap)
    ).json()
    assert {i["person_id"] for i in results["items"]} == {str(p.id) for p in people}


async def test_a_general_goal_must_say_who_to_look_for(client, db_session, queue):
    user = await make_user(db_session, "general-nobody@journeys.test")
    goal = await _general(db_session, user)

    response = await client.post(_runs(user, goal), headers=await cap_for(user))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "who_to_meet_missing"


async def test_a_meet_people_goal_keeps_its_own_words(client, db_session, queue):
    user = await make_user(db_session, "meet-own-words@journeys.test")
    goal = await meet_goal(db_session, user)

    opened = await client.post(_runs(user, goal), json=WORDS, headers=await cap_for(user))

    run = await pipeline_run_db.get_pipeline_run(
        db_session, user_id=user, run_id=UUID(opened.json()["run_id"])
    )
    assert run.params["intent"]["who"] == goal.intent["who"] != WORDS["who"]


async def test_a_running_search_for_someone_else_is_not_handed_back(client, db_session, queue):
    user = await make_user(db_session, "general-other-words@journeys.test")
    goal = await _general(db_session, user)
    cap = await cap_for(user)
    first = await client.post(_runs(user, goal), json=WORDS, headers=cap)

    same = await client.post(_runs(user, goal), json=WORDS, headers=cap)
    other = await client.post(
        _runs(user, goal), json={**WORDS, "who": "art directors"}, headers=cap
    )

    assert same.json()["run_id"] == first.json()["run_id"]
    assert other.status_code == 409
    assert other.json()["error"]["code"] == "search_already_running"


async def test_editing_a_general_goal_stops_the_people_search_for_the_old_one(
    client, db_session, queue
):
    user = await make_user(db_session, "general-edit@journeys.test")
    goal = await _general(db_session, user)
    opened = await client.post(_runs(user, goal), json=WORDS, headers=await cap_for(user))

    await goal_runs.edit_goal(
        db_session,
        user_id=user,
        goal_id=goal.id,
        body=GoalUpdate(intent={"what": "Find a gallery for my paintings"}),
    )

    run = await pipeline_run_db.get_pipeline_run(
        db_session, user_id=user, run_id=UUID(opened.json()["run_id"])
    )
    assert run.params["stop"] == "discard"


async def test_scored_people_with_an_email_can_be_written_to(db_session):
    user = await make_user(db_session, "general-drafts@journeys.test")
    goal = await _general(db_session, user)

    db_session.add_all(
        [
            _person(goal, "Ana Reed", email="ana@press.example", fit_score=80),
            _person(goal, "No Email", fit_score=90),
            _person(goal, "Not Scored", email="n@press.example"),
        ]
    )
    await db_session.flush()

    found = await agent_sending.fresh_contacts(db_session, user_id=user, goal_id=goal.id, limit=5)

    assert [c.person_name for c in found] == ["Ana Reed"]


def test_the_writer_is_told_what_a_general_goal_wants():
    text = outreach_meet.sender_sections(
        Profile(), {"what": "Find clients for my illustration work"}
    )

    assert "Find clients for my illustration work" in text


@pytest.mark.parametrize(("journey", "logged"), [("general", 0), ("job_seeker", 1)])
async def test_a_message_on_a_general_goal_is_never_sent_by_itself(
    db_session, mail, journey, logged
):
    owner = await auto._owner(db_session, f"held-{journey}@auto.test")
    goal_id, person_id = await auto._ready(db_session, owner, f"held-{journey}.com")
    await settings_service.update_settings(
        db_session, user_id=owner, sending_mode=SendingMode.automatic, auto_follow_ups=True
    )
    goal = await db_session.get(Goal, goal_id)
    goal.journey = journey
    await db_session.flush()

    first = await auto_service.consider_first_message(
        db_session, user_id=owner, goal_id=goal_id, person_id=person_id, rng=random.Random(1)
    )

    assert first == ("held" if journey == "general" else "scheduled")
    assert len(await auto._log(db_session, owner)) == logged
    if journey == "general":
        follow_up = await auto_service.consider_follow_up(
            db_session, user_id=owner, goal_id=goal_id, person_id=person_id, sequence_index=1
        )
        assert follow_up == "held"


async def test_the_people_found_are_listed_with_their_address(db_session):
    user = await make_user(db_session, "general-list@journeys.test")
    goal = await _general(db_session, user)
    db_session.add(_person(goal, "Ana Reed", email="ana@press.example", fit_score=80))
    await db_session.flush()

    found = await meet_service.get_goal_people(db_session, user_id=user, goal_id=goal.id)

    groups = [found.current, *found.earlier]
    listed = [p for g in groups if g for p in g.people] + found.in_progress
    assert [(p.name, p.email) for p in listed] == [("Ana Reed", "ana@press.example")]
    # The rest of the meet people journey stays closed to it.
    with pytest.raises(AppError):
        await meet_service.meet_goal(db_session, user_id=user, goal_id=goal.id)


async def test_nothing_is_written_to_someone_without_an_address(db_session):
    user = await make_user(db_session, "general-no-email@journeys.test")
    goal = await _general(db_session, user)

    with pytest.raises(AppError) as refused:
        await outreach_meet.ensure_email(
            db_session, user_id=user, goal_id=goal.id, person=_person(goal, "No Email")
        )

    assert refused.value.code == "person_has_no_email"


async def test_people_come_before_companies_in_what_was_found(db_session):
    user = await make_user(db_session, "general-order@journeys.test")
    goal = await _general(db_session, user)
    db_session.add_all(
        [
            Company(user_id=user, goal_id=goal.id, domain="press.example", match_source="agents"),
            _person(goal, "Ana Reed", email="ana@press.example", fit_score=80),
        ]
    )
    await db_session.flush()

    found = await agent_results.results(db_session, user_id=user, goal_id=goal.id)

    assert [i.name for i in found.items] == ["Ana Reed", "press.example"]
