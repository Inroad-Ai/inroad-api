"""The follow-up governor: the pure rules, then the quiet-thread list it feeds."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from app.models.person import Person
from app.outreach_governor.rules import GAP_DAYS, Action, Mailbox, next_step
from app.services import agent_sending
from tests.goal_helpers import goal_id_for
from tests.test_agent_sending import _contact, _give_material, _sent
from tests.test_contacts import _owner

NOW = datetime(2026, 12, 21, 12, tzinfo=UTC)


def _decide(**changes):
    base = {
        "replied": False,
        "closed": False,
        "bounced": False,
        "follow_ups_sent": 0,
        "last_sent_at": NOW - timedelta(days=10),
        "strong_facts": 3,
        "user_limit": 2,
        "ceiling": 3,
        "mailbox": Mailbox.healthy,
        "now": NOW,
    }
    return next_step(**{**base, **changes})


def test_a_due_follow_up_is_drafted():
    decision = _decide()
    assert decision.action is Action.draft and decision.reason == "due"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"replied": True}, "replied"),
        ({"bounced": True}, "bounced"),
        ({"closed": True}, "closed"),
        ({"mailbox": Mailbox.paused}, "mailbox_paused"),
    ],
)
def test_these_end_the_sequence(changes, reason):
    decision = _decide(**changes)
    assert decision.action is Action.stop and decision.reason == reason


def test_a_reply_beats_everything_else():
    assert _decide(replied=True, bounced=True, mailbox=Mailbox.paused).reason == "replied"


def test_each_follow_up_needs_a_new_fact():
    assert _decide(strong_facts=1).reason == "no_new_material"
    assert _decide(strong_facts=0).reason == "no_new_material"
    assert _decide(strong_facts=2).action is Action.draft
    assert _decide(strong_facts=2, follow_ups_sent=1).reason == "no_new_material"


def test_the_users_limit_and_the_ceiling_both_cap():
    assert _decide(follow_ups_sent=2, user_limit=2, strong_facts=9).reason == "limit_reached"
    assert _decide(follow_ups_sent=3, user_limit=9, ceiling=3, strong_facts=9).reason == (
        "limit_reached"
    )


def test_a_strained_mailbox_takes_one_follow_up_away():
    assert _decide(mailbox=Mailbox.strained, user_limit=1, strong_facts=9).reason == (
        "mailbox_strained"
    )
    assert _decide(mailbox=Mailbox.strained, user_limit=3, strong_facts=2).reason == (
        "mailbox_strained"
    )
    assert _decide(mailbox=Mailbox.strained, user_limit=2, strong_facts=9).action is Action.draft
    strained_second = _decide(mailbox=Mailbox.strained, user_limit=2, follow_ups_sent=1)
    assert strained_second.action is Action.stop


def test_gaps_grow_between_follow_ups():
    assert GAP_DAYS[0] < GAP_DAYS[1]
    soon = _decide(last_sent_at=NOW - timedelta(days=GAP_DAYS[0] - 1))
    assert soon.action is Action.wait and soon.reason == "too_soon"
    assert soon.earliest == NOW + timedelta(days=1)
    second = _decide(follow_ups_sent=1, last_sent_at=NOW - timedelta(days=GAP_DAYS[0]))
    assert second.action is Action.wait


async def _quiet(db, owner, goal_id):
    return [
        t.domain
        for t in await agent_sending.quiet_threads(
            db, user_id=owner, goal_id=goal_id, quiet_for=timedelta(days=7)
        )
    ]


async def test_a_person_with_nothing_new_to_say_is_not_followed_up(db_session):
    owner = await _owner(db_session, "nomaterial@governor.test")
    goal_id = await goal_id_for(db_session, owner)
    person = await _contact(db_session, owner, "plain.com")
    await _sent(db_session, owner, goal_id, person, 0, days_ago=8)

    assert await _quiet(db_session, owner, goal_id) == []


async def test_a_bounced_person_is_not_followed_up(db_session):
    owner = await _owner(db_session, "bounced@governor.test")
    goal_id = await goal_id_for(db_session, owner)
    person = await _contact(db_session, owner, "bounce.com")
    await _give_material(db_session, owner, "bounce.com")
    await _sent(db_session, owner, goal_id, person, 0, days_ago=8)
    assert await _quiet(db_session, owner, goal_id) == ["bounce.com"]

    await db_session.execute(update(Person).where(Person.id == person).values(outcome="bounced"))

    assert await _quiet(db_session, owner, goal_id) == []
