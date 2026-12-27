"""What is waiting to go out, and stopping it: switching automatic sending off
takes back what it queued and leaves what the person scheduled."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core.errors import AppError
from app.outreach_auto import queue
from app.schemas.settings import SendingMode
from app.services import outreach_queue, outreach_scheduling
from app.services import settings as settings_service
from tests.test_contacts import _owner
from tests.test_outreach_auto import _consider, _log, _ready
from tests.test_outreach_scheduling import _drafted


async def _automatic(db, owner, domain):
    goal_id, person_id = await _ready(db, owner, domain)
    await settings_service.update_settings(db, user_id=owner, sending_mode=SendingMode.automatic)
    await _consider(db, owner, goal_id, person_id)
    return goal_id, person_id


async def _by_hand(db, owner, domain, *, minutes=60):
    goal_id, person_id = await _drafted(db, owner, domain)
    await outreach_scheduling.schedule(
        db,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=0,
        send_at=datetime.now(UTC) + timedelta(minutes=minutes),
    )
    return person_id


async def _queued(db, owner):
    items = (await outreach_queue.list_scheduled(db, user_id=owner)).items
    return {item.person_id: item.automatic for item in items}


async def test_the_list_says_who_gets_what_and_which_were_automatic(db_session, mail):
    owner = await _owner(db_session, "list@queue.test")
    _, auto = await _automatic(db_session, owner, "auto-list.com")
    hand = await _by_hand(db_session, owner, "hand-list.com")

    items = (await outreach_queue.list_scheduled(db_session, user_id=owner)).items

    assert {i.person_id: i.automatic for i in items} == {auto: True, hand: False}
    assert all(i.person_name and i.email and i.subject and i.send_at for i in items)


async def test_switching_to_manual_stops_only_what_was_queued_automatically(db_session, mail):
    owner = await _owner(db_session, "stop@queue.test")
    _, auto = await _automatic(db_session, owner, "auto-stop.com")
    hand = await _by_hand(db_session, owner, "hand-stop.com")

    await settings_service.update_settings(
        db_session, user_id=owner, sending_mode=SendingMode.manual
    )

    assert await _queued(db_session, owner) == {hand: False}
    stopped = [e for e in await _log(db_session, owner) if e.reason == queue.STOPPED]
    assert [e.person_id for e in stopped] == [auto]


async def test_a_send_the_person_moved_is_theirs_and_survives_the_stop(db_session, mail):
    owner = await _owner(db_session, "moved@queue.test")
    goal_id, person_id = await _automatic(db_session, owner, "moved.com")
    await outreach_scheduling.schedule(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=0,
        send_at=datetime.now(UTC) + timedelta(days=2),
    )

    await settings_service.update_settings(
        db_session, user_id=owner, sending_mode=SendingMode.manual
    )

    assert await _queued(db_session, owner) == {person_id: False}


async def test_an_automatic_send_the_worker_pushed_back_can_still_be_stopped(db_session, mail):
    owner = await _owner(db_session, "pushed@queue.test")
    _, person_id = await _automatic(db_session, owner, "pushed.com")
    [entry] = await _log(db_session, owner)
    later = entry.send_at + timedelta(hours=1)
    [item] = (await outreach_queue.list_scheduled(db_session, user_id=owner)).items

    await queue.move(
        db_session,
        user_id=owner,
        person_id=person_id,
        sequence_index=0,
        planned=item.send_at,
        moved_to=later,
    )
    drafts = await queue.list_queued(db_session, user_id=owner)
    drafts[0][0].scheduled_for = later
    await db_session.flush()

    assert await _queued(db_session, owner) == {person_id: True}


async def test_only_the_owner_can_cancel_and_only_once(db_session, mail):
    owner = await _owner(db_session, "mine@queue.test")
    other = await _owner(db_session, "theirs@queue.test")
    await _by_hand(db_session, owner, "cancel.com")
    [item] = (await outreach_queue.list_scheduled(db_session, user_id=owner)).items

    with pytest.raises(AppError) as error:
        await outreach_queue.cancel(db_session, user_id=other, draft_id=item.id)
    assert error.value.code == "scheduled_email_not_found"
    assert await _queued(db_session, other) == {}

    await outreach_queue.cancel(db_session, user_id=owner, draft_id=item.id)

    assert await _queued(db_session, owner) == {}
    with pytest.raises(AppError):
        await outreach_queue.cancel(db_session, user_id=owner, draft_id=item.id)
