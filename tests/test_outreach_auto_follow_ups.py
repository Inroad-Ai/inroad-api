"""Automatic follow-ups: their own switch, off by default and only in automatic mode; sent
only when the governor says one is due and the same strict rules hold; the Gmail thread is
read again right before scheduling and nothing goes if it cannot be read; every decision is
logged."""

from __future__ import annotations

import random
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update

from app.db import outreach as outreach_db
from app.models.outreach_draft import OutreachDraft
from app.models.outreach_send_log import OutreachSendLog
from app.outreach_auto import service as auto_service
from app.outreach_auto.rules import MIN_OWN_APPROVALS, refusal
from app.outreach_evidence.schemas import Strength
from app.schemas.settings import SendingMode
from app.services import settings as settings_service
from app.services.connectors import gmail_api
from app.services.connectors.gmail_api import ThreadActivity
from tests.test_agent_sending import _contact, _give_material, _sent
from tests.test_contacts import _owner


def _ok(**changes):
    base = {
        "sequence_index": 1,
        "strongest": Strength.specific,
        "email_status": "verified",
        "warnings": [],
        "own_approvals": MIN_OWN_APPROVALS,
        "follow_ups_automatic": True,
    }
    return refusal(**{**base, **changes})


def test_a_follow_up_follows_the_same_strict_rules_once_the_person_allows_it():
    assert _ok() is None
    assert _ok(follow_ups_automatic=False) == "follow_ups_stay_manual"
    assert _ok(strongest=Strength.pointer) == "evidence_not_strong_enough"
    assert _ok(email_status="accept_all") == "address_not_verified"
    assert _ok(warnings=["x"]) == "draft_needs_a_look"
    assert _ok(own_approvals=0) == "new_account_approves_first"


async def _due(db, owner, domain, *, days_ago=6, auto=True, follow_ups=True):
    """A person written to `days_ago`, with two things worth saying and a follow-up drafted;
    for someone who has sent enough by hand."""
    goal_id = await _goal(db, owner)
    person_id = await _contact(db, owner, domain)
    await _give_material(db, owner, domain)
    await _sent(db, owner, goal_id, person_id, 0, days_ago=days_ago)
    await db.execute(
        update(OutreachDraft)
        .where(OutreachDraft.person_id == person_id, OutreachDraft.sequence_index == 0)
        .values(gmail_thread_id="thread-1")
    )
    await outreach_db.upsert_drafts(
        db,
        user_id=owner,
        person_id=person_id,
        drafts=[{"channel": "email", "sequence_index": 1, "subject": "Re", "body": "Following up"}],
        goal_id=goal_id,
    )
    for i in range(MIN_OWN_APPROVALS):
        other = await _contact(db, owner, f"earlier{i}-{domain}")
        await _sent(db, owner, goal_id, other, 0, days_ago=30)
    await settings_service.update_settings(
        db,
        user_id=owner,
        sending_mode=SendingMode.automatic if auto else SendingMode.manual,
        auto_follow_ups=follow_ups,
    )
    await db.flush()
    return goal_id, person_id


async def _goal(db, owner):
    from tests.goal_helpers import goal_id_for

    return await goal_id_for(db, owner)


@pytest.fixture
def thread(monkeypatch):
    """The mailbox as it is right now: what the thread holds, or None when it cannot be read."""
    state = {"activity": ThreadActivity(), "reads": 0}

    async def token(db, *, user_id, provider):
        return "token"

    async def mailbox(access_token):
        return "me@example.com"

    async def activity(access_token, **kwargs):
        state["reads"] += 1
        return state["activity"]

    from app.outreach_auto import service

    monkeypatch.setattr(service.connections_service, "get_valid_oauth_access_token", token)
    monkeypatch.setattr(gmail_api, "mailbox_address", mailbox)
    monkeypatch.setattr(gmail_api, "thread_activity", activity)
    return state


async def _consider(db, owner, goal_id, person_id):
    return await auto_service.consider_follow_up(
        db,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=1,
        rng=random.Random(1),
    )


async def _log(db, owner):
    return list(await db.scalars(select(OutreachSendLog).where(OutreachSendLog.user_id == owner)))


async def test_a_due_follow_up_is_scheduled_after_the_thread_was_read_again(
    db_session, mail, thread
):
    owner = await _owner(db_session, "due@followups.test")
    goal_id, person_id = await _due(db_session, owner, "due.com")

    result = await _consider(db_session, owner, goal_id, person_id)

    assert result == "scheduled" and thread["reads"] == 1
    [entry] = await _log(db_session, owner)
    assert (entry.action, entry.reason, entry.sequence_index) == (
        "scheduled",
        "rules_allowed_it",
        1,
    )
    assert entry.send_at is not None and entry.send_at > datetime.now(UTC)


@pytest.mark.parametrize(
    ("kwargs", "result"),
    [({"auto": False}, "manual"), ({"follow_ups": False}, "manual")],
)
async def test_follow_ups_stay_manual_unless_both_switches_are_on(
    db_session, mail, thread, kwargs, result
):
    owner = await _owner(db_session, f"off{len(kwargs)}{list(kwargs)[0]}@followups.test")
    goal_id, person_id = await _due(db_session, owner, "off.com", **kwargs)

    assert await _consider(db_session, owner, goal_id, person_id) == result
    assert await _log(db_session, owner) == [] and thread["reads"] == 0


async def test_a_reply_seen_just_now_stops_it(db_session, mail, thread):
    owner = await _owner(db_session, "replied@followups.test")
    goal_id, person_id = await _due(db_session, owner, "replied.com")
    thread["activity"] = ThreadActivity(replied=True)

    result = await _consider(db_session, owner, goal_id, person_id)

    assert result == "replied"
    [entry] = await _log(db_session, owner)
    assert (entry.action, entry.reason) == ("skipped", "replied")


async def test_a_thread_that_cannot_be_read_sends_nothing(db_session, mail, thread):
    owner = await _owner(db_session, "unreadable@followups.test")
    goal_id, person_id = await _due(db_session, owner, "unreadable.com")
    thread["activity"] = None

    result = await _consider(db_session, owner, goal_id, person_id)

    assert result == "thread_unreadable"
    [entry] = await _log(db_session, owner)
    assert (entry.action, entry.reason) == ("skipped", "thread_unreadable")


async def test_a_follow_up_not_yet_due_waits(db_session, mail, thread):
    owner = await _owner(db_session, "soon@followups.test")
    goal_id, person_id = await _due(db_session, owner, "soon.com", days_ago=1)

    result = await _consider(db_session, owner, goal_id, person_id)

    assert result == "follow_up_not_due" and thread["reads"] == 0


async def test_the_switch_is_off_until_the_person_turns_it_on(db_session):
    owner = await _owner(db_session, "switch@followups.test")

    before = await settings_service.get_settings(db_session, user_id=owner)
    after = await settings_service.update_settings(db_session, user_id=owner, auto_follow_ups=True)

    assert before.auto_follow_ups is False and after.auto_follow_ups is True


async def test_a_follow_up_an_agent_submits_goes_through_the_follow_up_rules(
    db_session, monkeypatch
):
    import uuid

    from app.services import agent_outreach

    asked: list[tuple[str, int]] = []

    async def follow_up(db, *, user_id, goal_id, person_id, sequence_index):
        asked.append(("follow_up", sequence_index))
        return "scheduled"

    async def first(db, *, user_id, goal_id, person_id):
        asked.append(("first", 0))
        return "manual"

    monkeypatch.setattr(agent_outreach.auto_send, "consider_follow_up", follow_up)
    monkeypatch.setattr(agent_outreach.auto_send, "consider_first_message", first)
    ids = {"user_id": uuid.uuid4(), "goal_id": uuid.uuid4(), "person_id": uuid.uuid4()}

    second = await agent_outreach._sending(None, sequence_index=1, hold=False, **ids)
    opener = await agent_outreach._sending(None, sequence_index=0, hold=False, **ids)
    held = await agent_outreach._sending(None, sequence_index=1, hold=True, **ids)

    assert (second, opener, held) == ("scheduled", "manual", "held")
    assert asked == [("follow_up", 1), ("first", 0)]
