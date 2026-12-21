"""Sending later: the database holds the time, a job sends what is due through
the one send path, and whatever stops a send is written on the draft."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.core.errors import AppError
from app.core.settings import settings
from app.db import outreach as outreach_db
from app.models.do_not_contact import DoNotContact
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.schemas.outreach import OutreachChannel, OutreachDraftEdit
from app.services import outreach as outreach_service
from app.services import outreach_scheduling, send_guard
from app.services.connectors.gmail_api import GmailSend
from tests.goal_helpers import goal_id_for
from tests.test_agent_sending import _contact
from tests.test_contacts import _owner


@pytest.fixture
def mail(monkeypatch) -> list[str]:
    """A connected Gmail that records who it was asked to send to."""
    sent: list[str] = []

    async def token(db, *, user_id, provider):
        return "token"

    async def send(access_token, *, to, subject, body, thread_id=None):
        sent.append(to)
        return GmailSend(message_id=f"m{len(sent)}", thread_id=f"t{len(sent)}")

    gmail = outreach_scheduling.outreach_gmail
    monkeypatch.setattr(gmail.connections_service, "get_valid_oauth_access_token", token)
    monkeypatch.setattr(gmail.gmail_api, "send_message", send)
    return sent


async def _drafted(db, owner, domain, *, sequence_index=0):
    goal_id = await goal_id_for(db, owner)
    person_id = await _contact(db, owner, domain)
    await outreach_db.upsert_drafts(
        db,
        user_id=owner,
        person_id=person_id,
        drafts=[
            {"channel": "email", "sequence_index": sequence_index, "subject": "Hi", "body": "b"}
        ],
        goal_id=goal_id,
    )
    return goal_id, person_id


async def _schedule(db, owner, goal_id, person_id, when, *, sequence_index=0):
    await outreach_scheduling.schedule(
        db,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
        send_at=when,
    )


async def _row(db, person_id) -> OutreachDraft:
    return await db.scalar(
        select(OutreachDraft)
        .where(OutreachDraft.person_id == person_id, OutreachDraft.channel == "email")
        .execution_options(populate_existing=True)
    )


def _soon() -> datetime:
    return datetime.now(UTC) + timedelta(hours=1)


async def test_nothing_goes_before_its_time_and_editing_takes_it_back(db_session, mail):
    owner = await _owner(db_session, "later@schedule.test")
    goal_id, person_id = await _drafted(db_session, owner, "later.com")
    when = _soon()
    await _schedule(db_session, owner, goal_id, person_id, when)

    assert (await _row(db_session, person_id)).scheduled_for == when
    assert not await outreach_scheduling.send_due(db_session, user_id=owner)
    await outreach_service.save_draft_edit(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        channel=OutreachChannel.email,
        edit=OutreachDraftEdit(body="changed"),
    )
    assert not await outreach_scheduling.send_due(
        db_session, user_id=owner, now=when + timedelta(minutes=1)
    )
    assert mail == []


async def test_a_due_email_is_sent_once(db_session, mail):
    owner = await _owner(db_session, "once@schedule.test")
    goal_id, person_id = await _drafted(db_session, owner, "once.com")
    when = _soon()
    await _schedule(db_session, owner, goal_id, person_id, when)

    due = when + timedelta(seconds=30)
    assert await outreach_scheduling.send_due(db_session, user_id=owner, now=due)
    assert not await outreach_scheduling.send_due(db_session, user_id=owner, now=due)

    row = await _row(db_session, person_id)
    assert len(mail) == 1 and row.sent_at and row.scheduled_for is None and not row.send_error


async def test_two_due_together_both_go_one_after_the_gap(db_session, mail, monkeypatch):
    owner = await _owner(db_session, "two@schedule.test")
    goal_id, first = await _drafted(db_session, owner, "first.com")
    _, second = await _drafted(db_session, owner, "second.com")
    when = _soon()
    await _schedule(db_session, owner, goal_id, first, when)
    await _schedule(db_session, owner, goal_id, second, when)

    due = when + timedelta(seconds=30)
    assert await outreach_scheduling.send_due(db_session, user_id=owner, now=due)
    assert not await outreach_scheduling.send_due(db_session, user_id=owner, now=due)

    waiting = [r for r in [await _row(db_session, p) for p in (first, second)] if not r.sent_at]
    assert len(waiting) == 1 and waiting[0].scheduled_for > due and not waiting[0].send_error

    monkeypatch.setattr(settings, "send_min_gap_seconds", 0)
    assert await outreach_scheduling.send_due(
        db_session, user_id=owner, now=due + timedelta(minutes=3)
    )
    assert len(mail) == 2


async def test_the_daily_limit_moves_it_later_and_says_so(db_session, mail, monkeypatch):
    owner = await _owner(db_session, "cap@schedule.test")
    goal_id, person_id = await _drafted(db_session, owner, "cap.com")
    when = _soon()
    await _schedule(db_session, owner, goal_id, person_id, when)
    monkeypatch.setattr(send_guard, "daily_cap", lambda first_send, now: 0)

    due = when + timedelta(seconds=30)
    assert not await outreach_scheduling.send_due(db_session, user_id=owner, now=due)

    row = await _row(db_session, person_id)
    assert row.scheduled_for == due + outreach_scheduling.CAP_RETRY
    assert row.send_error == outreach_scheduling.DAILY_LIMIT and mail == []


async def test_a_refusal_at_send_time_is_written_on_the_draft(db_session, mail):
    owner = await _owner(db_session, "dnc@schedule.test")
    goal_id, person_id = await _drafted(db_session, owner, "dnc.com")
    when = _soon()
    await _schedule(db_session, owner, goal_id, person_id, when)
    db_session.add(DoNotContact(user_id=owner, kind="domain", value="dnc.com"))
    await db_session.commit()

    assert not await outreach_scheduling.send_due(
        db_session, user_id=owner, now=when + timedelta(seconds=30)
    )

    row = await _row(db_session, person_id)
    assert row.scheduled_for is None and "not to contact" in row.send_error and mail == []
    # Known at scheduling time, so it is refused there too.
    with pytest.raises(AppError) as refused:
        await _schedule(db_session, owner, goal_id, person_id, _soon())
    assert refused.value.code == "recipient_do_not_contact"


async def test_a_send_that_never_finished_is_not_tried_again(db_session, mail):
    owner = await _owner(db_session, "died@schedule.test")
    goal_id, person_id = await _drafted(db_session, owner, "died.com")
    when = _soon()
    await _schedule(db_session, owner, goal_id, person_id, when)
    row = await _row(db_session, person_id)
    claim = {"user_id": owner, "draft_id": row.id, "planned": when, "now": when}
    assert await outreach_db.claim_send(db_session, **claim)
    assert not await outreach_db.claim_send(db_session, **claim)  # one worker only

    later = when + outreach_scheduling.CLAIM_GIVE_UP + timedelta(minutes=1)
    assert not await outreach_scheduling.send_due(db_session, user_id=owner, now=later)

    row = await _row(db_session, person_id)
    assert row.send_error == outreach_scheduling.UNCONFIRMED
    assert row.scheduled_for is None and mail == []


async def test_a_day_late_is_too_late(db_session, mail):
    owner = await _owner(db_session, "late@schedule.test")
    goal_id, person_id = await _drafted(db_session, owner, "late.com")
    when = _soon()
    await _schedule(db_session, owner, goal_id, person_id, when)

    assert not await outreach_scheduling.send_due(
        db_session, user_id=owner, now=when + timedelta(days=2)
    )

    assert (await _row(db_session, person_id)).send_error == outreach_scheduling.OVERDUE
    assert mail == []


async def test_a_follow_up_does_not_go_after_they_replied(db_session, mail):
    owner = await _owner(db_session, "replied@schedule.test")
    goal_id, person_id = await _drafted(db_session, owner, "answered.com", sequence_index=1)
    when = _soon()
    await _schedule(db_session, owner, goal_id, person_id, when, sequence_index=1)
    await db_session.execute(update(Person).where(Person.id == person_id).values(stage="replied"))
    await db_session.commit()

    assert not await outreach_scheduling.send_due(
        db_session, user_id=owner, now=when + timedelta(seconds=30)
    )

    assert (await _row(db_session, person_id)).send_error == outreach_scheduling.REPLIED
    assert mail == []


async def test_a_time_in_the_past_or_too_far_ahead_is_refused(db_session, mail):
    owner = await _owner(db_session, "bad@schedule.test")
    goal_id, person_id = await _drafted(db_session, owner, "bad.com")
    for when in (datetime.now(UTC) - timedelta(minutes=5), datetime.now(UTC) + timedelta(days=40)):
        with pytest.raises(AppError) as refused:
            await _schedule(db_session, owner, goal_id, person_id, when)
        assert refused.value.code == "schedule_time_invalid"


async def test_the_cron_queues_one_job_for_each_user_with_something_due(
    db_session, mail, monkeypatch
):
    from app.jobs import send_scheduled as job
    from tests.career_arc_builders import FakeRedis

    queue = FakeRedis()
    monkeypatch.setattr(job, "get_arq_pool", lambda: queue)
    owner = await _owner(db_session, "cron@schedule.test")
    goal_id, person_id = await _drafted(db_session, owner, "cron.com")
    await _schedule(db_session, owner, goal_id, person_id, _soon())
    assert await job.fan_out(db_session) == 0

    await db_session.execute(
        update(OutreachDraft)
        .where(OutreachDraft.person_id == person_id)
        .values(scheduled_for=datetime.now(UTC) - timedelta(minutes=1))
    )
    await db_session.commit()

    assert await job.fan_out(db_session) == 1
    assert queue.enqueued[-1][0] == "send_user_due_job"


async def test_schedule_and_cancel_are_routes_on_a_persons_outreach():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        paths = (await client.get("/openapi.json")).json()["paths"]
    route = paths["/api/people/{person_id}/outreach/send/{sequence_index}/schedule"]
    assert {"post", "delete"} <= route.keys()
