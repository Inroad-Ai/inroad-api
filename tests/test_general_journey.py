"""A goal that fits none of the four paths: it is its own journey, worked by agents.
Agents starts on it when it is made, and the person reads its research, picks one of its
next steps to run, and sees what was found."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select, update

from app.core.security import create_access_token
from app.core.settings import settings
from app.models.person import Person
from app.schemas.agents import GoalResults, ResultItem
from app.services import agent_capability, agent_handoff, agents_client, goal_research
from tests import test_internal_agents as internal
from tests.helpers import make_user

caps, client, cap_for = internal.caps, internal.client, internal.cap_for
# Kept before the `agents` fixture replaces mint, for calls made as agents itself.
_real_mint = agent_capability.mint


def _auth(user) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user)}"}


class _Agents:
    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []
        self.suggestions = [
            {"label": "Look at funding", "reason": "Two firms raised", "objective": "Find funding"},
            {"label": "Look at events", "reason": "A summit is near", "objective": "Find events"},
        ]

    async def start_goal_plan(self, **kwargs: Any) -> None:
        self.started.append(kwargs)

    async def goal_plan(self, *, user_id, goal_id) -> dict[str, Any]:
        return {
            "status": "running",
            "steps": [{"label": "Planning", "state": "done"}],
            "summary": "Live web search was not available.",
        }

    async def goal_suggestions(self, *, user_id, goal_id) -> list[dict[str, Any]]:
        return self.suggestions


@pytest.fixture
def agents(monkeypatch) -> _Agents:
    fake = _Agents()
    monkeypatch.setattr(agent_handoff, "enabled", lambda: True)
    monkeypatch.setattr(agents_client, "start_goal_plan", fake.start_goal_plan)
    monkeypatch.setattr(agents_client, "goal_plan", fake.goal_plan)
    monkeypatch.setattr(agents_client, "goal_suggestions", fake.goal_suggestions)
    monkeypatch.setattr("app.services.agent_capability.mint", _mint)
    return fake


def _person(user, goal_id: str, name: str, org: str = "Volt Grid") -> Person:
    return Person(
        user_id=user,
        goal_id=UUID(goal_id),
        name=name,
        role_category="other",
        org_name=org,
        source="agents",
        dedup_key=f"{name}:{org}",
    )


async def _mint(user_id, **kwargs) -> str:
    return "cap"


async def _make_goal(client, user, journey="general", **intent) -> dict[str, Any]:
    body = {
        "journey": journey,
        "title": "Find freelance clients",
        "intent": intent or {"what": "Find freelance design clients", "kind": "freelance clients"},
    }
    if journey == "explore":
        body = {"journey": "explore", "title": "Batteries", "intent": {"industry": "Batteries"}}
    response = await client.post("/api/goals", json=body, headers=_auth(user))
    assert response.status_code == 201, response.text
    return response.json()


async def test_a_general_goal_needs_to_say_what_it_is_for(client, db_session):
    user = await make_user(db_session, "general-bad@journeys.test")

    response = await client.post(
        "/api/goals",
        json={"journey": "general", "title": "Something", "intent": {}},
        headers=_auth(user),
    )

    assert response.status_code == 422


@pytest.mark.parametrize("journey", ["general", "explore"])
async def test_agents_starts_working_a_goal_that_has_no_search_of_its_own(
    client, db_session, agents, journey
):
    user = await make_user(db_session, f"start-{journey}@journeys.test")

    goal = await _make_goal(client, user, journey)

    [started] = agents.started
    assert str(started["goal_id"]) == goal["id"]
    assert started["trigger"] == "goal_created" and started["request"] is None


async def test_without_agents_a_general_goal_is_still_saved(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "agents_enabled", False)
    user = await make_user(db_session, "no-agents@journeys.test")

    goal = await _make_goal(client, user)

    assert goal["journey"] == "general"


async def test_the_research_of_a_goal_is_its_plan_next_steps_and_results(
    client, db_session, agents
):
    user = await make_user(db_session, "read-research@journeys.test")
    goal = await _make_goal(client, user)

    body = (await client.get(f"/api/goals/{goal['id']}/research", headers=_auth(user))).json()
    other = await make_user(db_session, "other-research@journeys.test")
    stranger = await client.get(f"/api/goals/{goal['id']}/research", headers=_auth(other))

    assert body["plan"]["status"] == "running"
    assert body["plan"]["summary"] == "Live web search was not available."
    assert [s["label"] for s in body["suggestions"]] == ["Look at funding", "Look at events"]
    assert "objective" not in body["suggestions"][0] and body["results"]["items"] == []
    assert stranger.status_code == 404


async def test_what_research_found_is_shown_with_a_link_that_is_safe(
    client, db_session, agents, monkeypatch
):
    user = await make_user(db_session, "findings@journeys.test")
    goal = await _make_goal(client, user)
    found = {"kind": "fact", "name": "Harbour Hospital sponsors nurses", "quote": "We sponsor"}
    # Among the results too, and still where it was while the research ran.
    listed = {"kind": "company", "name": "Listed Ltd", "quote": "q", "url": "https://l.example/"}

    async def plan(*, user_id, goal_id) -> dict[str, Any]:
        return {
            "status": "completed",
            "steps": [],
            "summary": "",
            "findings": [
                {**found, "url": "https://harbour.example/visas", "why": "You need a sponsor"},
                {**found, "name": "Bad link", "url": "javascript:alert(1)"},
                {**listed, "domain": "listed.example", "industry": "Healthcare"},
            ],
        }

    async def results(*args, **kwargs) -> GoalResults:
        return GoalResults(status="completed", items=[ResultItem(name="Listed Ltd")])

    monkeypatch.setattr(agents_client, "goal_plan", plan)
    monkeypatch.setattr("app.services.agent_results.results", results)

    body = (await client.get(f"/api/goals/{goal['id']}/research", headers=_auth(user))).json()

    assert body["findings"] == [
        {
            "kind": "fact",
            "name": "Harbour Hospital sponsors nurses",
            "quote": "We sponsor",
            "url": "https://harbour.example/visas",
            "why": "You need a sponsor",
            "title": None,
            "org": None,
            "domain": None,
            "industry": None,
            "person_id": None,
            "has_email": False,
        },
        {
            **listed,
            "why": None,
            "title": None,
            "org": None,
            "domain": "listed.example",
            "industry": "Healthcare",
            "person_id": None,
            "has_email": False,
        },
    ]


async def test_a_person_research_found_can_be_written_to_once_the_goal_holds_them(
    client, db_session, agents, monkeypatch
):
    user = await make_user(db_session, "found-person@journeys.test")
    goal = await _make_goal(client, user)
    other_goal = await _make_goal(client, user, "explore")
    for goal_id, name in [
        (goal["id"], "Ana  Climate"),
        (goal["id"], "Two Same"),
        (goal["id"], "Turned Down"),
        (other_goal["id"], "Other Goal"),
    ]:
        db_session.add(_person(user, goal_id, name))
    db_session.add(_person(user, goal["id"], "Two Same", org="Elsewhere"))
    await db_session.commit()
    await db_session.execute(
        update(Person).where(Person.name == "Turned Down").values(outcome="wrong_person")
    )
    await db_session.execute(
        update(Person).where(Person.name == "Ana  Climate").values(email="ana@volt.example")
    )
    await db_session.commit()
    db_session.add(_person(user, goal["id"], "Lost Mail", org="Volt Grid"))
    await db_session.flush()
    await db_session.execute(
        update(Person)
        .where(Person.name == "Lost Mail")
        .values(email="lost@volt.example", email_status="bounced")
    )
    await db_session.commit()
    names = ["ana climate", "Two Same", "Turned Down", "Other Goal", "Not Held"]
    # Two people share a name, and the organization says which one was found.
    placed = [("Two Same", "Elsewhere"), ("Lost Mail", "Volt Grid"), ("Lost Mail", "Acme")]

    async def plan(*, user_id, goal_id) -> dict[str, Any]:
        found = {"quote": "Runs the grid team", "url": "https://volt.example/team"}
        return {
            "status": "running",
            "steps": [],
            "summary": "",
            "findings": [{**found, "kind": "person", "name": name} for name in names]
            + [{**found, "kind": "person", "name": n, "org": org} for n, org in placed]
            + [{**found, "kind": "fact", "name": "Ana Climate wins a prize"}],
        }

    async def results(*args, **kwargs) -> GoalResults:
        return GoalResults(status="none", items=[])

    monkeypatch.setattr(agents_client, "goal_plan", plan)
    monkeypatch.setattr("app.services.agent_results.results", results)

    body = (await client.get(f"/api/goals/{goal['id']}/research", headers=_auth(user))).json()

    ana = await db_session.scalar(select(Person.id).where(Person.name == "Ana  Climate"))
    elsewhere = await db_session.scalar(select(Person.id).where(Person.org_name == "Elsewhere"))
    lost = await db_session.scalar(select(Person.id).where(Person.name == "Lost Mail"))
    assert [(f["person_id"], f["has_email"]) for f in body["findings"]] == [
        (str(ana), True),
        *[(None, False)] * 4,
        (str(elsewhere), False),
        (str(lost), False),
        *[(None, False)] * 2,
    ]


async def test_pressing_a_next_step_starts_research_on_that_angle(client, db_session, agents):
    user = await make_user(db_session, "press@journeys.test")
    goal = await _make_goal(client, user)
    agents.started.clear()

    response = await client.post(
        f"/api/goals/{goal['id']}/research", json={"suggestion": 1}, headers=_auth(user)
    )
    bad = await client.post(
        f"/api/goals/{goal['id']}/research", json={"suggestion": 9}, headers=_auth(user)
    )

    assert response.status_code == 202, response.text
    assert agents.started[0]["request"] == "Find events"
    assert agents.started[0]["trigger"] == "suggestion"
    assert bad.status_code == 422 and len(agents.started) == 1


async def test_what_a_general_goal_found_includes_people_and_companies(client, db_session, agents):
    from app.pipelines.meet_people.db import meet_people as meet_db
    from app.pipelines.meet_people.schemas.meet import Candidate
    from app.pipelines.meet_people.schemas.sourcing import SourcingPersonSource
    from app.services import companies as companies_service

    user = await make_user(db_session, "general-results@journeys.test")
    goal = await _make_goal(client, user)
    goal_id = __import__("uuid").UUID(goal["id"])
    await companies_service.save_matched_company(
        db_session,
        user_id=user,
        goal_id=goal_id,
        domain="found.example",
        matched_role_title=None,
        matched_role_url=None,
        matched_posted_text=None,
        fit_reasons=["Found by research"],
        verified_via="agents",
        match_source="agents",
    )
    await meet_db.save_found(
        db_session,
        user_id=user,
        goal_id=goal_id,
        people=[
            Candidate(
                name="Ana Climate",
                org="Volt Grid",
                why="Founder",
                sources=[
                    SourcingPersonSource(
                        url="https://v.example/", kind="web_page", quote="Ana Climate"
                    )
                ],
            )
        ],
    )
    await db_session.commit()

    body = (await client.get(f"/api/goals/{goal['id']}/research", headers=_auth(user))).json()

    assert sorted(i["name"] for i in body["results"]["items"]) == ["Ana Climate", "found.example"]


async def test_starting_research_automatically_spends_the_same_allowance(
    client, db_session, agents, monkeypatch
):
    from app.core.rate_limit_policies import RateLimit

    monkeypatch.setattr(
        goal_research, "GOAL_RESEARCH_PER_USER", RateLimit("goal-research:user", 0, 60)
    )
    user = await make_user(db_session, "spent@journeys.test")

    goal = await _make_goal(client, user)
    pressed = await client.post(
        f"/api/goals/{goal['id']}/research", json={"suggestion": None}, headers=_auth(user)
    )

    # The goal is saved either way; no plan was started and a press is told to wait.
    assert agents.started == [] and pressed.status_code == 429


async def test_a_next_step_that_moved_since_the_page_loaded_is_refused(client, db_session, agents):
    user = await make_user(db_session, "moved@journeys.test")
    goal = await _make_goal(client, user)
    agents.started.clear()

    moved = await client.post(
        f"/api/goals/{goal['id']}/research",
        json={"suggestion": 0, "label": "Look at events"},
        headers=_auth(user),
    )
    same = await client.post(
        f"/api/goals/{goal['id']}/research",
        json={"suggestion": 1, "label": "Look at events"},
        headers=_auth(user),
    )

    assert moved.status_code == 422
    assert same.status_code == 202 and agents.started[0]["request"] == "Find events"


async def test_every_journey_shows_and_runs_its_next_steps(client, db_session, agents):
    user = await make_user(db_session, "seeker-steps@journeys.test")
    response = await client.post(
        "/api/goals",
        json={"journey": "job_seeker", "title": "Backend roles", "intent": {}},
        headers=_auth(user),
    )
    goal = response.json()
    agents.started.clear()

    body = (await client.get(f"/api/goals/{goal['id']}/research", headers=_auth(user))).json()
    pressed = await client.post(
        f"/api/goals/{goal['id']}/research", json={"suggestion": 0}, headers=_auth(user)
    )

    assert [s["label"] for s in body["suggestions"]] == ["Look at funding", "Look at events"]
    assert pressed.status_code == 202, pressed.text
    assert agents.started[0]["request"] == "Find funding"


async def test_editing_what_a_research_goal_is_about_plans_it_again(client, db_session, agents):
    user = await make_user(db_session, "edit-research@journeys.test")
    goal = await _make_goal(client, user, "explore")
    agents.started.clear()

    response = await client.patch(
        f"/api/goals/{goal['id']}",
        json={"intent": {"industry": "Solar"}},
        headers=_auth(user),
    )
    renamed = await client.patch(
        f"/api/goals/{goal['id']}", json={"title": "Solar power"}, headers=_auth(user)
    )

    assert response.status_code == 200 and renamed.status_code == 200
    [started] = agents.started
    assert started["trigger"] == "goal_changed" and started["request"] is None


async def test_a_research_goal_made_in_chat_starts_its_research(client, db_session, agents, caps):
    user = await make_user(db_session, "chat-general@journeys.test")

    response = await client.post(
        f"/internal/v1/users/{user}/goals",
        json={
            "journey": "general",
            "title": "Museum shops",
            "intent": {"what": "Sell prints to museum shops", "kind": "museum shops"},
        },
        headers={"X-Inroad-Capability": await _real_mint(user, ttl_seconds=60)},
    )

    assert response.status_code == 201, response.text
    [started] = agents.started
    assert started["trigger"] == "goal_created"


async def test_companies_read_on_the_web_come_before_keyword_matches(client, db_session, agents):
    from app.services import companies as companies_service

    user = await make_user(db_session, "web-first@journeys.test")
    goal = await _make_goal(client, user)
    goal_id = __import__("uuid").UUID(goal["id"])
    for domain, source in (("web.example", "agent_web"), ("keyword.example", "agents")):
        await companies_service.save_matched_company(
            db_session,
            user_id=user,
            goal_id=goal_id,
            domain=domain,
            matched_role_title=None,
            matched_role_url=None,
            matched_posted_text=None,
            fit_reasons=["reason"],
            verified_via="agents",
            match_source=source,
        )
    from sqlalchemy import text

    # The keyword match is the newer one, so date order alone would show it first.
    await db_session.execute(
        text("update companies set updated_at = now() + interval '1 minute' where domain = :d"),
        {"d": "keyword.example"},
    )

    body = (await client.get(f"/api/goals/{goal['id']}/research", headers=_auth(user))).json()

    assert [i["name"] for i in body["results"]["items"]][:2] == ["web.example", "keyword.example"]
