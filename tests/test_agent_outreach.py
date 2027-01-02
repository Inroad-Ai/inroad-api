"""inroad-agents writes outreach itself: it reads what a message may be written
from, submits its message, and gets it checked, saved and, only when nothing
holds it back, scheduled by the person's sending mode."""

from __future__ import annotations

from app.billing import service as billing_service
from app.core.settings import settings
from app.db import outreach as outreach_db
from app.db import pipeline_run as pipeline_run_db
from app.jobs import draft_outreach as draft_job
from app.outreach_auto import service as auto_send
from app.schemas.agents import OutreachSubmitIn
from app.schemas.settings import SendingMode
from app.services import agent_capability, agent_handoff, agent_outreach, agents_client
from app.services import outreach as outreach_service
from app.services import settings as settings_service
from tests import test_internal_agents as internal
from tests.goal_helpers import goal_id_for
from tests.meet_people.fakes import use_sessions
from tests.test_outreach import ANSWER, DRAFTED, FakeProvider, _patch_pool, _setup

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


def _use_provider(monkeypatch, provider) -> None:
    class Resolved:
        def __init__(self) -> None:
            self.provider = provider

        async def aclose(self) -> None:
            return None

    async def resolve(*args, **kwargs):
        return Resolved()

    monkeypatch.setattr(draft_job.llm_resolver, "resolve_provider", resolve)


async def _draft_run(db_session, monkeypatch, email: str):
    pool = _patch_pool(monkeypatch)
    use_sessions(monkeypatch, db_session)
    user, goal, person = await _person(db_session, email)
    run = await outreach_service.start_outreach_draft_run(
        db_session, user_id=user, goal_id=goal, person_id=person.id, angle="hello"
    )
    return pool, user, goal, person, run


def _agents_on(monkeypatch, handed: list) -> None:
    async def start_outreach(**kwargs):
        handed.append(kwargs)

    monkeypatch.setattr(agent_handoff, "enabled", lambda: True)
    monkeypatch.setattr(agents_client, "start_outreach", start_outreach)
    monkeypatch.setattr(agent_capability, "_override", internal._Caps())


async def _reload(db_session, user, run_id):
    run = await pipeline_run_db.get_pipeline_run(db_session, user_id=user, run_id=run_id)
    await db_session.refresh(run)
    return run


async def test_a_draft_run_is_handed_to_agents(db_session, monkeypatch):
    pool, user, goal, person, run = await _draft_run(db_session, monkeypatch, "hand@agents.test")
    handed: list = []
    _agents_on(monkeypatch, handed)

    await draft_job.draft_outreach_job({}, str(run.id), str(user), str(goal))

    [sent] = handed
    assert (sent["person_id"], sent["sequence_index"], sent["angle"]) == (person.id, 0, "hello")
    assert sent["hold"] is False and sent["capability"]
    found = await _reload(db_session, user, run.id)
    assert (found.status, found.handed_off_to) == ("running", "inroad-agents")


async def test_when_agents_cannot_be_reached_the_api_writes(db_session, monkeypatch):
    pool, user, goal, person, run = await _draft_run(db_session, monkeypatch, "down@agents.test")
    _agents_on(monkeypatch, [])

    async def down(**kwargs):
        raise agents_client.AGENTS_UNAVAILABLE

    monkeypatch.setattr(agents_client, "start_outreach", down)
    _use_provider(monkeypatch, FakeProvider(DRAFTED))

    await draft_job.draft_outreach_job({}, str(run.id), str(user), str(goal))

    found = await _reload(db_session, user, run.id)
    assert (found.status, found.handed_off_to) == ("completed", None)
    assert await outreach_db.list_drafts(
        db_session, user_id=user, person_id=person.id, goal_id=goal
    )


async def test_a_run_agents_could_not_finish_goes_back_to_the_api_writer(
    client, db_session, monkeypatch
):
    pool, user, goal, person, run = await _draft_run(db_session, monkeypatch, "back@agents.test")
    _agents_on(monkeypatch, [])
    await draft_job.draft_outreach_job({}, str(run.id), str(user), str(goal))
    queued = len(pool.enqueued)

    response = await client.post(
        f"/internal/v1/runs/{run.id}/finish",
        json={"user_id": str(user), "status": "failed", "error_code": "writer_failed"},
        headers=await cap_for(user),
    )

    assert response.status_code == 204, response.text
    found = await _reload(db_session, user, run.id)
    assert (found.status, found.handed_off_to, found.params["writer"]) == ("pending", None, "api")
    assert len(pool.enqueued) == queued + 1


async def test_a_refused_message_is_not_tried_again_by_the_api(client, db_session, monkeypatch):
    pool, user, goal, person, run = await _draft_run(db_session, monkeypatch, "nouse@agents.test")
    _agents_on(monkeypatch, [])
    await draft_job.draft_outreach_job({}, str(run.id), str(user), str(goal))

    await client.post(
        f"/internal/v1/runs/{run.id}/finish",
        json={"user_id": str(user), "status": "failed", "error_code": "draft_not_usable"},
        headers=await cap_for(user),
    )

    found = await _reload(db_session, user, run.id)
    assert (found.status, found.error_code) == ("failed", "draft_not_usable")
    assert "could not write" in found.error


async def test_a_sent_message_is_never_written_over(client, db_session):
    user, goal, person = await _person(db_session, "resend@agents.test")
    cap = await cap_for(user)
    await client.post(f"{_route(user, goal, person)}/submit", json=_answer(), headers=cap)
    for channel in ("email", "linkedin"):
        await outreach_db.mark_sent(
            db_session,
            user_id=user,
            person_id=person.id,
            channel=channel,
            sequence_index=0,
            goal_id=goal,
        )

    response = await client.post(
        f"{_route(user, goal, person)}/submit", json=_answer(), headers=cap
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "outreach_already_sent"
    [email] = [
        d
        for d in await outreach_db.list_drafts(
            db_session, user_id=user, person_id=person.id, goal_id=goal
        )
        if d.channel == "email"
    ]
    assert email.sent_at is not None


async def test_a_message_only_the_angle_justifies_is_held(client, db_session, monkeypatch):
    user, goal, person = await _person(db_session, "angle@agents.test")
    considered: list = []

    async def consider(*args, **kwargs):
        considered.append(kwargs)
        return "scheduled"

    monkeypatch.setattr(auto_send, "consider_first_message", consider)
    numbered = ANSWER.message.replace("twice", "for 40 clients")

    response = await client.post(
        f"{_route(user, goal, person)}/submit",
        json=_answer(message=numbered, angle="I have 40 clients"),
        headers=await cap_for(user),
    )

    assert response.status_code == 200, response.text
    assert response.json()["sending"] == "held" and considered == []


async def test_a_writer_cannot_sign_the_message_itself(client, db_session):
    user, goal, person = await _person(db_session, "signoff@agents.test")

    response = await client.post(
        f"{_route(user, goal, person)}/submit",
        json=_answer(message=f"{ANSWER.message}\n\nRegards,\nSomeone Else"),
        headers=await cap_for(user),
    )

    assert response.status_code == 422
    assert "sign-off" in response.json()["error"]["message"]


def test_a_founder_sign_off_is_always_the_senders():
    body = OutreachSubmitIn(
        subject="Hello",
        message="Hi Maya,\n\nOne line.\n\nRegards,\nSomeone Else",
        linkedin_message="Hi Maya, one line.",
    )

    drafted = agent_outreach._founder_draft(body, "Ada Lovelace")

    assert drafted.email_body == "Hi Maya,\n\nOne line.\n\nRegards,\nAda Lovelace"


async def test_submit_returns_the_text_that_was_saved_opt_out_included(client, db_session):
    user, goal, person = await _person(db_session, "optout@agents.test")

    body = (
        await client.post(
            f"{_route(user, goal, person)}/submit", json=_answer(), headers=await cap_for(user)
        )
    ).json()

    [email] = [
        d
        for d in await outreach_db.list_drafts(
            db_session, user_id=user, person_id=person.id, goal_id=goal
        )
        if d.channel == "email"
    ]
    assert body["email_body"] == email.body


async def test_a_message_written_from_a_chat_is_paid_for_and_one_with_a_run_is_not_twice(
    client, db_session, monkeypatch
):
    monkeypatch.setattr(settings, "billing_enabled", True)
    monkeypatch.setattr(settings, "free_drafts", 1)
    monkeypatch.setattr(settings, "credits_draft", 1)
    user, goal, person = await _person(db_session, "paid@agents.test")
    route, cap = _route(user, goal, person), await cap_for(user)

    async def used() -> int:
        actions = (await billing_service.overview(db_session, user_id=user)).actions
        return next(a.free_used for a in actions if a.action == "draft")

    # Reading the brief checks for credits and takes none; a refused message takes none either.
    assert (await client.get(f"{route}/brief", headers=cap)).status_code == 200
    bad = _answer(message=ANSWER.message.replace("twice", "for 40 clients"))
    assert (await client.post(f"{route}/submit", json=bad, headers=cap)).status_code == 422
    assert await used() == 0

    assert (await client.post(f"{route}/submit", json=_answer(), headers=cap)).status_code == 200
    assert await used() == 1
    refused = await client.get(f"{route}/brief", headers=cap)
    assert refused.status_code == 402
    assert refused.json()["error"]["code"] == "out_of_credits"

    # The run was paid for when it started.
    await pipeline_run_db.create_pipeline_run(
        db_session,
        user_id=user,
        goal_id=goal,
        kind="outreach_draft",
        params={},
        subject=f"{person.id}:0",
    )
    assert (await client.get(f"{route}/brief", headers=cap)).status_code == 200
    assert (await client.post(f"{route}/submit", json=_answer(), headers=cap)).status_code == 200
    assert await used() == 1
