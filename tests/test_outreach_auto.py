"""Automatic sending: off unless the user chose it, every refusal written to
the log, and only a strong, verified, unwarned first message goes out."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.models.outreach_send_log import OutreachSendLog
from app.models.person import Person
from app.outreach_auto import db as auto_db
from app.outreach_auto import service as auto_service
from app.outreach_auto.rules import MIN_OWN_APPROVALS, refusal
from app.outreach_evidence.schemas import Strength
from app.pipelines.meet_people.models.meet_people import PersonSource
from app.schemas.settings import SendingMode
from app.services import settings as settings_service
from tests.goal_helpers import goal_id_for
from tests.test_agent_sending import _contact, _sent
from tests.test_contacts import _owner
from tests.test_outreach_scheduling import _drafted, mail  # noqa: F401

GITHUB_QUOTE = "Ada Lovelace. Builds compilers. Repositories: engine (Rust, 4.2k stars)."


def _ok(**changes):
    base = {
        "sequence_index": 0,
        "strongest": Strength.specific,
        "email_status": "verified",
        "warnings": [],
        "own_approvals": MIN_OWN_APPROVALS,
    }
    return refusal(**{**base, **changes})


def test_a_strong_verified_first_message_is_allowed():
    assert _ok() is None


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"sequence_index": 1}, "follow_ups_stay_manual"),
        ({"strongest": Strength.pointer}, "evidence_not_strong_enough"),
        ({"strongest": None}, "evidence_not_strong_enough"),
        ({"email_status": "accept_all"}, "address_not_verified"),
        ({"email_status": None}, "address_not_verified"),
        ({"warnings": ["message_too_similar"]}, "draft_needs_a_look"),
        ({"own_approvals": MIN_OWN_APPROVALS - 1}, "new_account_approves_first"),
    ],
)
def test_each_refusal_has_its_own_reason(changes, reason):
    assert _ok(**changes) == reason


async def _ready(db, owner, domain, *, approvals=MIN_OWN_APPROVALS):
    """A person with a strong source and a verified address, drafted, for a
    user who has already sent `approvals` messages by hand."""
    goal_id, person_id = await _drafted(db, owner, domain)
    db.add(
        PersonSource(
            user_id=owner,
            person_id=person_id,
            kind="github",
            url=f"https://github.com/{domain}",
            quote=GITHUB_QUOTE,
        )
    )
    for i in range(approvals):
        other = await _contact(db, owner, f"earlier{i}-{domain}")
        await _sent(db, owner, goal_id, other, 0, days_ago=20)
    await db.flush()
    return goal_id, person_id


async def _log(db, owner):
    return list(await db.scalars(select(OutreachSendLog).where(OutreachSendLog.user_id == owner)))


async def _consider(db, owner, goal_id, person_id):
    await auto_service.consider_first_message(
        db, user_id=owner, goal_id=goal_id, person_id=person_id, rng=random.Random(1)
    )


async def test_manual_mode_does_nothing_and_logs_nothing(db_session, mail):
    owner = await _owner(db_session, "manual@auto.test")
    goal_id, person_id = await _ready(db_session, owner, "manual.com")

    await _consider(db_session, owner, goal_id, person_id)

    assert await _log(db_session, owner) == []


async def test_automatic_mode_schedules_a_strong_verified_message(db_session, mail):
    owner = await _owner(db_session, "auto@auto.test")
    goal_id, person_id = await _ready(db_session, owner, "auto.com")
    await settings_service.update_settings(
        db_session, user_id=owner, sending_mode=SendingMode.automatic
    )

    await _consider(db_session, owner, goal_id, person_id)

    [entry] = await _log(db_session, owner)
    assert (entry.action, entry.reason) == ("scheduled", "rules_allowed_it")
    assert entry.send_at is not None and entry.send_at > datetime.now(UTC)


async def test_a_second_message_is_spaced_after_the_first(db_session, mail):
    owner = await _owner(db_session, "spaced@auto.test")
    goal_id, first = await _ready(db_session, owner, "one.com")
    _, second = await _drafted(db_session, owner, "two.com")
    db_session.add(
        PersonSource(
            user_id=owner,
            person_id=second,
            kind="github",
            url="https://github.com/two",
            quote=GITHUB_QUOTE,
        )
    )
    await settings_service.update_settings(
        db_session, user_id=owner, sending_mode=SendingMode.automatic
    )

    await _consider(db_session, owner, goal_id, first)
    await _consider(db_session, owner, goal_id, second)

    times = sorted(e.send_at for e in await _log(db_session, owner))
    assert times[1] - times[0] >= timedelta(minutes=2)


async def test_a_new_account_is_refused_and_it_says_why(db_session, mail):
    owner = await _owner(db_session, "new@auto.test")
    goal_id, person_id = await _ready(db_session, owner, "new.com", approvals=0)
    await settings_service.update_settings(
        db_session, user_id=owner, sending_mode=SendingMode.automatic
    )

    await _consider(db_session, owner, goal_id, person_id)

    [entry] = await _log(db_session, owner)
    assert (entry.action, entry.reason) == ("skipped", "new_account_approves_first")
    assert entry.send_at is None


async def test_a_refusal_from_the_send_guard_is_logged_too(db_session, mail):
    owner = await _owner(db_session, "guard@auto.test")
    goal_id, person_id = await _ready(db_session, owner, "guard.com")
    await db_session.execute(update(Person).where(Person.id == person_id).values(outcome="bounced"))
    await db_session.execute(
        update(Person).where(Person.id == person_id).values(email_status="bounced")
    )
    await settings_service.update_settings(
        db_session, user_id=owner, sending_mode=SendingMode.automatic
    )

    await _consider(db_session, owner, goal_id, person_id)

    [entry] = await _log(db_session, owner)
    assert entry.action == "skipped" and entry.reason == "address_not_verified"


async def test_the_log_is_scoped_to_its_owner(db_session):
    owner = await _owner(db_session, "mine@auto.test")
    other = await _owner(db_session, "theirs@auto.test")
    goal_id = await goal_id_for(db_session, owner)
    other_goal = await goal_id_for(db_session, other)
    person = await _contact(db_session, other, "theirs.com")
    await auto_db.add_log(
        db_session,
        user_id=other,
        goal_id=other_goal,
        person_id=person,
        sequence_index=0,
        action="skipped",
        reason="x",
    )

    rows, total = await auto_db.list_log(
        db_session, user_id=owner, goal_id=goal_id, limit=10, offset=0
    )

    assert rows == [] and total == 0


async def test_sending_mode_defaults_to_manual_and_can_be_changed(db_session):
    owner = await _owner(db_session, "mode@auto.test")
    assert (await settings_service.get_settings(db_session, user_id=owner)).sending_mode is (
        SendingMode.manual
    )

    updated = await settings_service.update_settings(
        db_session, user_id=owner, sending_mode=SendingMode.automatic
    )

    assert updated.sending_mode is SendingMode.automatic


async def test_an_automatic_message_that_went_out_is_not_a_manual_approval(db_session, mail):
    owner = await _owner(db_session, "count@auto.test")
    goal_id, person_id = await _ready(db_session, owner, "count.com")
    await settings_service.update_settings(
        db_session, user_id=owner, sending_mode=SendingMode.automatic
    )
    await _consider(db_session, owner, goal_id, person_id)
    assert await auto_db.auto_sent_count(db_session, user_id=owner) == 0

    await _sent(db_session, owner, goal_id, person_id, 0, days_ago=0)

    assert await auto_db.auto_sent_count(db_session, user_id=owner) == 1
    assert await auto_db.sent_email_count(db_session, user_id=owner) == MIN_OWN_APPROVALS + 1
