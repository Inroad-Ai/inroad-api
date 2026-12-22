"""What agents needs to work every journey: the founder's product in the
context, runs it can open and follow for founder and meet people goals, and
one read of any goal's results that never carries an email address."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.rate_limit_policies import RateLimit
from app.core.security import create_access_token
from app.core.settings import settings
from app.db import pipeline_run as pipeline_run_db
from app.goals import dispatch
from app.goals import runs as goal_runs
from app.goals import service as goals_service
from app.goals.schemas import GoalCreate
from app.jobs import pipeline_job
from app.journeys.founder import service as founder_service
from app.models.do_not_contact import DoNotContact
from app.models.person import Person
from app.pipelines.meet_people.jobs import find_people as job_module
from app.pipelines.meet_people.models.meet_people import PersonSource
from app.pipelines.meet_people.services import agent_stage
from app.schemas.settings import RoutineUpdate
from app.services import agent_handoff
from app.services import companies as companies_service
from app.services import settings as settings_service
from tests import test_internal_agents as internal
from tests.career_arc_builders import FakeRedis
from tests.founder_customers.test_runs import _goal as founder_goal
from tests.helpers import make_user
from tests.meet_people.fakes import (
    FakeModel,
    FakeSourcing,
    meet_goal,
    use_model,
    use_sessions,
    use_sourcing,
)

# The same signed client and capability store as the other internal route tests.
caps, client, cap_for = internal.caps, internal.client, internal.cap_for


@pytest.fixture
def queue(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: fake)
    monkeypatch.setattr(agent_stage, "get_arq_pool", lambda: fake)
    return fake


def _base(user, goal) -> str:
    return f"/internal/v1/users/{user}/goals/{goal}"


async def _run_of(db_session, user, run_id):
    return await pipeline_run_db.get_pipeline_run(db_session, user_id=user, run_id=run_id)


async def test_a_founder_goals_product_reaches_the_context(client, db_session):
    user = await make_user(db_session, "ctx-founder@journeys.test")
    goal = await founder_goal(db_session, user)
    # Reading the products moves the first one off the goal's intent.
    await founder_service.list_products(db_session, user_id=user, goal_id=goal.id)

    body = (
        await client.get(f"/internal/v1/users/{user}/context", headers=await cap_for(user))
    ).json()

    [found] = body["goals"]
    assert found["intent"]["product"]["name"] == "LabSprint"
    assert [t["name"] for t in found["intent"]["customer_types"]][0] == "Teams moving to containers"


async def test_agents_opens_a_founder_run_and_gets_the_same_one_again(client, db_session, queue):
    user = await make_user(db_session, "open-founder@journeys.test")
    goal = await founder_goal(db_session, user)

    first = await client.post(f"{_base(user, goal.id)}/founder/runs", headers=await cap_for(user))
    again = await client.post(f"{_base(user, goal.id)}/founder/runs", headers=await cap_for(user))

    assert first.status_code == 201, first.text
    assert again.json()["run_id"] == first.json()["run_id"]
    run = await _run_of(db_session, user, first.json()["run_id"])
    assert (run.kind, run.status, run.handed_off_to) == (
        "founder_customers",
        "running",
        "inroad-agents",
    )
    # Its own stages accept it, and the pipeline job was never queued.
    assert queue.enqueued == []


async def test_a_founder_product_that_is_not_filled_in_is_refused(client, db_session, queue):
    user = await make_user(db_session, "empty-founder@journeys.test")
    goal = await founder_goal(db_session, user, intent={})

    response = await client.post(
        f"{_base(user, goal.id)}/founder/runs", headers=await cap_for(user)
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "founder_product_incomplete"


async def test_agents_runs_a_meet_people_search_as_a_stage(client, db_session, queue, monkeypatch):
    use_sessions(monkeypatch, db_session)
    use_model(monkeypatch, FakeModel())
    use_sourcing(monkeypatch, FakeSourcing())
    monkeypatch.setattr("app.services.connectors.enrichment.resolve_credentials", _no_credentials)
    user = await make_user(db_session, "stage-meet@journeys.test")
    goal = await meet_goal(db_session, user)
    cap = await cap_for(user)

    opened = await client.post(f"{_base(user, goal.id)}/meet-people/runs", headers=cap)
    assert opened.status_code == 201, opened.text
    run_id = opened.json()["run_id"]
    stage = f"{_base(user, goal.id)}/meet-people/runs/{run_id}/stages/search"
    queued = await client.post(stage, headers=cap)
    assert queued.status_code == 202
    assert queue.enqueued[-1][0] == "meet_people_agent_stage_job"

    await agent_stage.run_stage(db_session, None, user_id=user, run_id=run_id)

    status = (await client.get(stage, headers=cap)).json()
    assert status["status"] == "done" and status["counts"]["people"] > 0
    results = (await client.get(f"{_base(user, goal.id)}/results", headers=cap)).json()
    assert results["run_id"] == run_id and results["items"]
    person = results["items"][0]
    assert person["name"] and person["url"] and person["has_email"] is False
    assert "@" not in str(results)


async def _no_credentials(db, *, user_id):
    return {}


async def test_a_queued_meet_people_job_is_handed_to_agents(db_session, queue, monkeypatch):
    use_sessions(monkeypatch, db_session)
    handed: list[dict] = []

    async def hand_off(db, **kwargs):
        handed.append(kwargs)
        return pipeline_job.HANDED_OFF

    monkeypatch.setattr(agent_handoff, "enabled", lambda: True)
    monkeypatch.setattr(agent_handoff, "hand_off", hand_off)
    user = await make_user(db_session, "handoff-meet@journeys.test")
    goal = await meet_goal(db_session, user)
    from app.journeys.meet_people import service as meet_service

    started = await meet_service.start_run(db_session, user_id=user, goal_id=goal.id)

    await job_module.find_people_job({}, str(started.run_id), str(user), str(goal.id))

    assert handed[0]["journey"] == "meet_people" and handed[0]["kind"] == "meet_people_find"
    run = await _run_of(db_session, user, started.run_id)
    assert run.params["intent"]["who"]  # recorded before the hand-off


async def test_results_of_a_goal_with_no_search_yet(client, db_session):
    user = await make_user(db_session, "empty-results@journeys.test")
    goal = await meet_goal(db_session, user)

    body = (await client.get(f"{_base(user, goal.id)}/results", headers=await cap_for(user))).json()

    assert body == {"status": "none", "run_id": None, "items": []}


async def test_a_goal_made_in_chat_starts_its_first_search(client, db_session, queue):
    user = await make_user(db_session, "chat-goal@journeys.test")

    response = await client.post(
        f"/internal/v1/users/{user}/goals",
        json={
            "journey": "meet_people",
            "title": "Meet climate founders",
            "intent": {"who": "Climate founders"},
        },
        headers=await cap_for(user),
    )

    assert response.status_code == 201, response.text
    assert queue.enqueued[-1][0] == "find_people_job"


async def _busy_slot(db_session, user, monkeypatch) -> None:
    """The person's one allowed run is already going."""
    monkeypatch.setattr(settings, "max_concurrent_runs_per_user", 1)
    other = await goals_service.create_goal(
        db_session,
        user_id=user,
        body=GoalCreate(journey="meet_people", title="Busy search", intent={"who": "Someone"}),
    )
    run = await pipeline_run_db.create_pipeline_run(
        db_session, user_id=user, goal_id=other.id, kind="meet_people_find"
    )
    await pipeline_run_db.claim_run(db_session, run_id=run.id)


@pytest.mark.parametrize("journey", ["founder", "meet-people", "job-seeker"])
async def test_agents_cannot_open_a_run_past_the_persons_run_limit(
    client, db_session, queue, monkeypatch, journey
):
    user = await make_user(db_session, f"slots-{journey}@journeys.test")
    if journey == "founder":
        goal = await founder_goal(db_session, user)
    elif journey == "meet-people":
        goal = await meet_goal(db_session, user)
    else:
        goal = await goals_service.create_goal(
            db_session,
            user_id=user,
            body=GoalCreate(
                journey="job_seeker", title="Job", intent={"target_roles": ["Backend Engineer"]}
            ),
        )
    await _busy_slot(db_session, user, monkeypatch)

    response = await client.post(
        f"{_base(user, goal.id)}/{journey}/runs", headers=await cap_for(user)
    )

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "runs_at_limit"


async def test_an_automatic_first_search_counts_against_the_daily_quota(
    client, db_session, queue, monkeypatch
):
    monkeypatch.setattr(
        goal_runs, "MEET_PEOPLE_RUN_PER_USER", RateLimit("meet-people-run:user", 0, 60)
    )
    user = await make_user(db_session, "quota-first@journeys.test")

    response = await client.post(
        f"/internal/v1/users/{user}/goals",
        json={"journey": "meet_people", "title": "Meet founders", "intent": {"who": "Founders"}},
        headers=await cap_for(user),
    )

    # The goal is saved; only the search is left for later.
    assert response.status_code == 201
    assert queue.enqueued == []


async def test_the_generic_run_route_charges_the_meet_people_quota(
    client, db_session, queue, monkeypatch
):
    monkeypatch.setattr(
        goal_runs, "MEET_PEOPLE_RUN_PER_USER", RateLimit("meet-people-run:user", 0, 60)
    )
    user = await make_user(db_session, "quota-generic@journeys.test")
    goal = await meet_goal(db_session, user)

    response = await client.post(
        f"/api/goals/{goal.id}/runs",
        json={"kind": "meet_people_find"},
        headers={"Authorization": f"Bearer {create_access_token(user)}"},
    )

    assert response.status_code == 429, response.text
    assert queue.enqueued == []


async def test_the_context_says_when_nightly_drafting_is_on(client, db_session):
    user = await make_user(db_session, "nightly@journeys.test")
    await settings_service.update_settings(
        db_session, user_id=user, routine=RoutineUpdate(enabled=True)
    )

    body = (
        await client.get(f"/internal/v1/users/{user}/context", headers=await cap_for(user))
    ).json()

    assert body["nightly_drafts"] is True


async def test_people_a_research_session_finds_are_saved_with_their_quote(client, db_session):
    user = await make_user(db_session, "found-people@journeys.test")
    goal = await meet_goal(db_session, user)
    body = {
        "people": [
            {
                "name": "Ana Climate",
                "title": "Founder",
                "org": "Volt Grid",
                "why": "Builds batteries in Berlin",
                "quote": "Ana Climate founded Volt Grid.",
                "url": "https://voltgrid.example/about",
            }
        ]
    }

    first = await client.post(
        f"{_base(user, goal.id)}/people-found", json=body, headers=await cap_for(user)
    )
    again = await client.post(
        f"{_base(user, goal.id)}/people-found", json=body, headers=await cap_for(user)
    )

    assert first.status_code == 200, first.text
    assert (first.json()["saved"], again.json()["saved"]) == (1, 0)
    person = await db_session.scalar(select(Person).where(Person.user_id == user))
    assert (person.name, person.company_id, person.why) == (
        "Ana Climate",
        None,
        "Builds batteries in Berlin",
    )
    quote = await db_session.scalar(select(PersonSource.quote))
    assert quote == "Ana Climate founded Volt Grid."


async def test_results_of_a_founder_goal_include_companies_agents_found(client, db_session, queue):
    user = await make_user(db_session, "founder-companies@journeys.test")
    goal = await founder_goal(db_session, user)
    await companies_service.save_matched_company(
        db_session,
        user_id=user,
        goal_id=goal.id,
        domain="found.example",
        matched_role_title=None,
        matched_role_url=None,
        matched_posted_text=None,
        fit_score=None,
        fit_reasons=["Found by research"],
        verified_via="agents",
        match_source="agents",
    )
    await db_session.commit()

    body = (await client.get(f"{_base(user, goal.id)}/results", headers=await cap_for(user))).json()

    assert [i["name"] for i in body["items"]] == ["found.example"]


def _found(name, org="Volt Grid", quote=None, url="https://voltgrid.example/about"):
    return {
        "name": name,
        "org": org,
        "quote": quote or f"{name} founded {org}.",
        "url": url,
    }


async def test_found_people_pass_the_same_gates_as_a_search(client, db_session):
    user = await make_user(db_session, "found-gates@journeys.test")
    goal = await meet_goal(db_session, user)
    db_session.add(DoNotContact(user_id=user, kind="domain", value="blocked.example"))
    db_session.add(
        Person(
            user_id=user,
            goal_id=goal.id,
            name="Turned Down",
            role_category="other",
            stage="closed",
            dedup_key="x",
            org_name="Elsewhere",
        )
    )
    await db_session.commit()
    body = {
        "people": [
            # The quote never names the person: a page cannot vouch for a name it lacks.
            _found("Ghost Writer", quote="A page about batteries and nothing else."),
            # The user already turned this person down, under another organization.
            _found("Turned Down", org="Volt Grid"),
            {**_found("Block Listed", org="Blocked Co"), "org_domain": "blocked.example"},
            _found("Real Person"),
        ]
    }

    out = await client.post(
        f"{_base(user, goal.id)}/people-found", json=body, headers=await cap_for(user)
    )

    assert out.json()["saved"] == 1, out.text
    names = (await db_session.scalars(select(Person.name).where(Person.user_id == user))).all()
    assert sorted(names) == ["Real Person", "Turned Down"]
