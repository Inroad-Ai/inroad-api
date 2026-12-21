"""inroad-agents writes outreach itself: it reads what a message may be written
from, submits its message, and gets it checked, saved and, only when nothing
holds it back, scheduled by the person's sending mode."""

from __future__ import annotations

from app.db import outreach as outreach_db
from app.jobs import draft_outreach as draft_job
from app.outreach_auto import service as auto_send
from app.schemas.settings import SendingMode
from app.services import outreach as outreach_service
from app.services import settings as settings_service
from tests import test_internal_agents as internal
from tests.goal_helpers import goal_id_for
from tests.test_outreach import ANSWER, _patch_pool, _setup

caps, client, cap_for = internal.caps, internal.client, internal.cap_for


async def _person(db_session, email: str):
    user, person = await _setup(db_session, email=email)
    goal = await goal_id_for(db_session, user)
    return user, goal, person


def _route(user, goal, person, n: int = 0) -> str:
    return f"/internal/v1/users/{user}/goals/{goal}/people/{person.id}/outreach/{n}"


def _answer(**changes) -> dict:
    body = {"fact_id": ANSWER.fact_id, "subject": ANSWER.subject, "message": ANSWER.message}
    return {**body, **changes}


async def test_the_brief_gives_the_facts_and_the_sender_without_contact_details(client, db_session):
    user, goal, person = await _person(db_session, "brief@agents.test")

    body = (
        await client.get(f"{_route(user, goal, person)}/brief", headers=await cap_for(user))
    ).json()

    assert body["format"] == "message"
    assert body["recipient"]["name"] == person.name
    assert {"company-now"} <= {f["id"] for f in body["facts"]}
    assert "looking for work" in body["purpose_intro"]
    assert "Python" in body["sender"]
    assert "@" not in body["sender"] and "Name:" not in body["sender"]
    assert body["earlier"] == []


async def test_a_message_that_breaks_a_rule_is_refused_with_the_reason(client, db_session):
    user, goal, person = await _person(db_session, "refused@agents.test")
    invented = ANSWER.message.replace("twice", "for 40 clients")

    response = await client.post(
        f"{_route(user, goal, person)}/submit",
        json=_answer(message=invented),
        headers=await cap_for(user),
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "draft_rejected" and "40" in error["message"]
    assert (
        await outreach_db.list_drafts(db_session, user_id=user, person_id=person.id, goal_id=goal)
        == []
    )


async def test_a_checked_message_is_saved_on_both_channels(client, db_session):
    user, goal, person = await _person(db_session, "saved@agents.test")

    response = await client.post(
        f"{_route(user, goal, person)}/submit", json=_answer(), headers=await cap_for(user)
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["email_body"].startswith("Hi ") and ANSWER.message in body["email_body"]
    assert body["sending"] == "manual"
    drafts = await outreach_db.list_drafts(
        db_session, user_id=user, person_id=person.id, goal_id=goal
    )
    assert {d.channel for d in drafts} == {"email", "linkedin"}


async def test_a_held_message_is_never_scheduled(client, db_session, monkeypatch):
    user, goal, person = await _person(db_session, "held@agents.test")
    await settings_service.update_settings(
        db_session, user_id=user, sending_mode=SendingMode.automatic
    )
    considered: list = []

    async def consider(*args, **kwargs):
        considered.append(kwargs)
        return "scheduled"

    monkeypatch.setattr(auto_send, "consider_first_message", consider)
    cap = await cap_for(user)

    held = await client.post(
        f"{_route(user, goal, person)}/submit", json=_answer(hold=True), headers=cap
    )
    released = await client.post(
        f"{_route(user, goal, person)}/submit", json=_answer(), headers=cap
    )

    assert held.json()["sending"] == "held"
    assert released.json()["sending"] == "scheduled" and len(considered) == 1


async def test_a_draft_asked_for_through_the_card_route_is_held(client, db_session, monkeypatch):
    _patch_pool(monkeypatch)
    user, goal, person = await _person(db_session, "card@agents.test")
    seen: list = []

    async def start(db, **kwargs):
        seen.append(kwargs)
        return await original(db, **kwargs)

    original = outreach_service.start_outreach_draft_run
    monkeypatch.setattr(outreach_service, "start_outreach_draft_run", start)

    await client.post(_route(user, goal, person), json={}, headers=await cap_for(user))

    assert seen[0]["hold"] is True
    assert draft_job.should_consider_sending(0, {"hold": True}) is False
    assert draft_job.should_consider_sending(0, {}) is True
    assert draft_job.should_consider_sending(1, {}) is False


async def test_the_brief_for_a_follow_up_carries_the_earlier_message(client, db_session):
    user, goal, person = await _person(db_session, "followbrief@agents.test")
    cap = await cap_for(user)
    await client.post(f"{_route(user, goal, person)}/submit", json=_answer(), headers=cap)

    body = (await client.get(f"{_route(user, goal, person, 1)}/brief", headers=cap)).json()

    assert body["earlier"][0]["subject"] == ANSWER.subject
