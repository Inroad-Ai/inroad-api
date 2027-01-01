"""Scheduled emails of a paused or done goal wait, and go out after it is
active again."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.core.errors import AppError
from app.core.settings import settings
from app.db import outreach as outreach_db
from app.goals import held_sends
from app.goals import service as goals_service
from app.models.outreach_draft import OutreachDraft
from app.models.outreach_send_log import OutreachSendLog
from app.services import outreach_queue, outreach_scheduling
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner
from tests.test_outreach_scheduling import _drafted, _row, _schedule, _soon

STOP = {"paused": goals_service.pause_goal, "done": goals_service.finish_goal}


async def _plan(db, person_id, when) -> None:
    await db.execute(
        update(OutreachDraft)
        .where(OutreachDraft.person_id == person_id)
        .values(scheduled_for=when, send_claimed_at=None)
    )
    await db.commit()


async def _items(db, owner) -> dict:
    items = (await outreach_queue.list_scheduled(db, user_id=owner)).items
    return {item.person_id: item for item in items}


@pytest.mark.parametrize("status", ["paused", "done"])
async def test_it_waits_while_the_goal_is_not_active(db_session, mail, status):
    owner = await _owner(db_session, f"{status}@held.test")
    goal_id, person_id = await _drafted(db_session, owner, "held.com")
    when = _soon()
    await _schedule(db_session, owner, goal_id, person_id, when)
    assert (await _items(db_session, owner))[person_id].held_by is None

    goal = await STOP[status](db_session, user_id=owner, goal_id=goal_id)
    due = when + timedelta(days=3)
    assert not await outreach_scheduling.send_due(db_session, user_id=owner, now=due)

    row = await _row(db_session, person_id)
    assert mail == [] and row.scheduled_for == when and row.send_error is None
    assert (await _items(db_session, owner))[person_id].held_by == goal.title


async def test_the_send_job_is_not_called_for_held_emails(db_session, mail):
    owner = await _owner(db_session, "cron@held.test")
    goal_id, person_id = await _drafted(db_session, owner, "cron.com")
    await _plan(db_session, person_id, datetime.now(UTC) - timedelta(minutes=5))
    assert owner in await outreach_scheduling.users_due(db_session)

    await goals_service.pause_goal(db_session, user_id=owner, goal_id=goal_id)

    assert owner not in await outreach_scheduling.users_due(db_session)


async def test_pausing_just_before_the_send_stops_it(db_session, mail):
    owner = await _owner(db_session, "race@held.test")
    goal_id, person_id = await _drafted(db_session, owner, "race.com")
    when = _soon()
    await _schedule(db_session, owner, goal_id, person_id, when)
    found = await outreach_db.next_due_send(db_session, user_id=owner, now=when)
    assert found is not None

    await goals_service.pause_goal(db_session, user_id=owner, goal_id=goal_id)

    assert not await outreach_db.claim_send(
        db_session, user_id=owner, draft_id=found.id, planned=when, now=when
    )


async def test_another_goal_keeps_sending(db_session, mail):
    owner = await _owner(db_session, "other@held.test")
    held_goal, held = await _drafted(db_session, owner, "first.com")
    _, going = await _drafted(db_session, owner, "second.com")
    other_goal = await goal_id_for(db_session, owner, "founder")
    await db_session.execute(
        update(OutreachDraft).where(OutreachDraft.person_id == going).values(goal_id=other_goal)
    )
    past = datetime.now(UTC) - timedelta(minutes=5)
    await _plan(db_session, held, past - timedelta(minutes=5))
    await _plan(db_session, going, past)
    await goals_service.finish_goal(db_session, user_id=owner, goal_id=held_goal)

    found = await outreach_db.next_due_send(db_session, user_id=owner, now=datetime.now(UTC))

    assert found.person_id == going


async def test_reopening_gives_missed_emails_a_new_time_in_order(db_session, mail):
    owner = await _owner(db_session, "reopen@held.test")
    goal_id, second = await _drafted(db_session, owner, "second.com")
    _, first = await _drafted(db_session, owner, "first.com")
    _, later = await _drafted(db_session, owner, "later.com")
    await goals_service.finish_goal(db_session, user_id=owner, goal_id=goal_id)
    now = datetime.now(UTC)
    to_come = now + timedelta(days=2)
    await _plan(db_session, first, now - timedelta(days=9))
    await _plan(db_session, second, now - timedelta(days=4))
    await _plan(db_session, later, to_come)

    await goals_service.resume_goal(db_session, user_id=owner, goal_id=goal_id)

    times = [(await _row(db_session, p)).scheduled_for for p in (first, second, later)]
    assert times[0] >= now + held_sends.RELEASE_AFTER
    assert times[1] - times[0] == timedelta(seconds=settings.send_min_gap_seconds)
    assert times[2] == to_come
    assert await outreach_scheduling.send_due(
        db_session, user_id=owner, now=times[0] + timedelta(seconds=5)
    )
    assert len(mail) == 1 and (await _row(db_session, first)).sent_at


async def test_resuming_an_active_goal_moves_nothing(db_session, mail):
    owner = await _owner(db_session, "active@held.test")
    goal_id, person_id = await _drafted(db_session, owner, "active.com")
    past = datetime.now(UTC) - timedelta(minutes=1)
    await _plan(db_session, person_id, past)

    await goals_service.resume_goal(db_session, user_id=owner, goal_id=goal_id)

    assert (await _row(db_session, person_id)).scheduled_for == past


async def test_an_automatic_email_is_still_automatic_after_reopening(db_session, mail):
    owner = await _owner(db_session, "auto@held.test")
    goal_id, person_id = await _drafted(db_session, owner, "auto.com")
    past = datetime.now(UTC) - timedelta(days=2)
    await _plan(db_session, person_id, past)
    db_session.add(
        OutreachSendLog(
            user_id=owner,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=0,
            action="scheduled",
            reason="rules_allowed_it",
            send_at=past,
        )
    )
    await goals_service.pause_goal(db_session, user_id=owner, goal_id=goal_id)
    await goals_service.resume_goal(db_session, user_id=owner, goal_id=goal_id)

    item = (await _items(db_session, owner))[person_id]
    assert item.automatic and item.held_by is None and item.send_at > datetime.now(UTC)
    logged = await db_session.scalar(
        select(OutreachSendLog.send_at).where(OutreachSendLog.person_id == person_id)
    )
    assert logged == item.send_at


async def test_a_held_email_can_be_cancelled_and_none_can_be_added(db_session, mail):
    owner = await _owner(db_session, "cancel@held.test")
    goal_id, person_id = await _drafted(db_session, owner, "cancel.com")
    await _schedule(db_session, owner, goal_id, person_id, _soon())
    await goals_service.pause_goal(db_session, user_id=owner, goal_id=goal_id)

    with pytest.raises(AppError) as error:
        await _schedule(db_session, owner, goal_id, person_id, _soon())
    assert error.value.code == "goal_not_active"
    item = (await _items(db_session, owner))[person_id]
    await outreach_queue.cancel(db_session, user_id=owner, draft_id=item.id)
    assert await _items(db_session, owner) == {}
