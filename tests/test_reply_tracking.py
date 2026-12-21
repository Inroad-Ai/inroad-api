"""Replies end a thread: a follow-up goes into the first message's Gmail
thread, and a reply there (read from headers only, never bodies) marks the
person as replied so no more follow-ups are offered."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select, update

from app.core.errors import AppError
from app.core.settings import settings
from app.db import outreach as outreach_db
from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.services import agent_sending, outreach_scheduling, reply_tracking
from app.services.connectors import gmail_api
from app.services.connectors.gmail_api import GmailSend
from tests.goal_helpers import goal_id_for
from tests.test_agent_sending import _contact
from tests.test_contacts import _owner


def _gmail(monkeypatch, sends: list[dict]) -> None:
    async def token(db, *, user_id, provider):
        return "token"

    async def send(access_token, *, to, subject, body, thread_id=None):
        sends.append({"subject": subject, "thread_id": thread_id})
        return GmailSend(message_id=f"m{len(sends)}", thread_id="thread-1")

    monkeypatch.setattr(
        agent_sending.outreach_gmail.connections_service, "get_valid_oauth_access_token", token
    )
    monkeypatch.setattr(agent_sending.outreach_gmail.gmail_api, "send_message", send)


async def test_a_follow_up_goes_into_the_first_messages_thread(db_session, monkeypatch):
    # Two sends in a row: the gap between sends has its own tests.
    monkeypatch.setattr(settings, "send_min_gap_seconds", 0)
    sends: list[dict] = []
    _gmail(monkeypatch, sends)
    owner = await _owner(db_session, "thread@reply.test")
    goal_id = await goal_id_for(db_session, owner)
    person_id = await _contact(db_session, owner, "thread.com")

    for seq, subject in ((0, "Hello"), (1, "Re: Hello")):
        await agent_sending.send_approved(
            db_session,
            user_id=owner,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=seq,
            subject=subject,
            body="b",
        )

    assert sends == [
        {"subject": "Hello", "thread_id": None},
        {"subject": "Re: Hello", "thread_id": "thread-1"},
    ]
    first = await db_session.scalar(
        select(OutreachDraft).where(
            OutreachDraft.person_id == person_id, OutreachDraft.sequence_index == 0
        )
    )
    assert (first.gmail_thread_id, first.gmail_message_id) == ("thread-1", "m1")


def _thread(monkeypatch, status: int, messages: list[str | dict]) -> None:
    """Each message is a From address, or its headers."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert "format=metadata" in str(request.url)
        found = [{"From": m} if isinstance(m, str) else m for m in messages]
        body = [
            {"payload": {"headers": [{"name": k, "value": v} for k, v in h.items()]}} for h in found
        ]
        return httpx.Response(status, json={"messages": body})

    monkeypatch.setattr(
        gmail_api, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


async def _activity(own: str = "me@mine.com", recipient: str | None = "ana@clinic.com"):
    return await gmail_api.thread_activity(
        "t",
        thread_id="x",
        own_address=own,
        recipient=recipient,
        since=datetime(2026, 1, 1, tzinfo=UTC),
    )


def _bounce(address: str, subject: str = "Delivery Status Notification (Failure)") -> dict:
    return {
        "From": "Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
        "Subject": subject,
        "Auto-Submitted": "auto-replied",
        "X-Failed-Recipients": address,
    }


_OUT_OF_OFFICE = {"From": "ana@clinic.com", "Subject": "Away", "Auto-Submitted": "auto-replied"}


async def test_a_thread_counts_as_replied_when_someone_else_wrote_in_it(monkeypatch):
    _thread(monkeypatch, 200, ["Me <me@mine.com>", "Ana <ana@clinic.com>"])
    assert (await _activity()).replied
    _thread(monkeypatch, 200, ["Me <me@mine.com>"])
    found = await _activity()
    assert not found.replied and not found.bounced
    _thread(monkeypatch, 403, [])  # connected before reply tracking: no permission to look
    assert await _activity() is None


async def test_bounces_delays_and_automatic_replies_are_not_replies(monkeypatch):
    _thread(monkeypatch, 200, ["me@mine.com", _bounce("ana@clinic.com")])
    found = await _activity()
    assert found.bounced and not found.replied
    for message in (
        _bounce("ana@clinic.com", "Delivery Status Notification (Delay)"),
        _bounce("old@clinic.com"),  # an address since corrected
        _OUT_OF_OFFICE,
        {"From": "ana@clinic.com", "Precedence": "auto_reply"},
    ):
        _thread(monkeypatch, 200, ["me@mine.com", message])
        found = await _activity()
        assert not found.bounced and not found.replied, message


async def test_a_notice_older_than_the_send_is_ignored(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        headers = [{"name": k, "value": v} for k, v in _bounce("ana@clinic.com").items()]
        old = {"internalDate": "1000", "payload": {"headers": headers}}
        return httpx.Response(200, json={"messages": [old]})

    monkeypatch.setattr(
        gmail_api, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    assert not (await _activity()).bounced


async def _sent(db, monkeypatch, name: str):
    """A user who has emailed one person, with their mailbox readable."""
    _gmail(monkeypatch, [])
    owner = await _owner(db, f"{name}@bounce.test")
    goal_id = await goal_id_for(db, owner)
    person_id = await _contact(db, owner, f"{name}.com")
    await agent_sending.send_approved(
        db,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=0,
        subject="Hello",
        body="b",
    )

    async def mailbox(access_token):
        return "me@mine.com"

    monkeypatch.setattr(reply_tracking.gmail_api, "mailbox_address", mailbox)
    return owner, goal_id, person_id


async def test_a_bounce_marks_the_address_bad_and_stops_what_was_scheduled(db_session, monkeypatch):
    owner, goal_id, person_id = await _sent(db_session, monkeypatch, "gone")
    await outreach_db.upsert_drafts(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        drafts=[{"channel": "email", "sequence_index": 1, "subject": "Re: Hello", "body": "b"}],
    )
    await db_session.execute(
        update(OutreachDraft)
        .where(OutreachDraft.person_id == person_id, OutreachDraft.sequence_index == 1)
        .values(scheduled_for=datetime.now(UTC) + timedelta(days=3))
    )
    await db_session.commit()
    person = await db_session.get(Person, person_id)
    _thread(monkeypatch, 200, ["me@mine.com", _bounce(person.email)])

    assert await reply_tracking.check_replies(db_session, user_id=owner) == 1

    await db_session.refresh(person)
    assert (person.outcome, person.email_status, person.stage != "replied") == (
        "bounced",
        "bounced",
        True,
    )
    follow_up = await db_session.scalar(
        select(OutreachDraft)
        .where(OutreachDraft.person_id == person_id, OutreachDraft.sequence_index == 1)
        .execution_options(populate_existing=True)
    )
    assert follow_up.scheduled_for is None
    assert follow_up.send_error == outreach_scheduling.BOUNCED
    assert await reply_tracking.check_replies(db_session, user_id=owner) == 0  # once only


async def test_two_bounces_pause_sending(db_session, monkeypatch):
    monkeypatch.setattr(settings, "send_min_gap_seconds", 0)
    owner, goal_id, first = await _sent(db_session, monkeypatch, "pause")
    second = await _contact(db_session, owner, "pause-two.com")
    third = await _contact(db_session, owner, "pause-three.com")

    async def send(person_id):
        await agent_sending.send_approved(
            db_session,
            user_id=owner,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=0,
            subject="Hello",
            body="b",
        )

    await send(second)
    addresses = [(await db_session.get(Person, p)).email for p in (first, second)]
    _thread(monkeypatch, 200, ["me@mine.com", _bounce(", ".join(addresses))])
    assert await reply_tracking.check_replies(db_session, user_id=owner) == 2

    with pytest.raises(AppError) as paused:
        await send(third)
    assert paused.value.code == "send_paused_bounces"


async def test_a_reply_marks_the_person_replied_and_the_company_responded(db_session, monkeypatch):
    sends: list[dict] = []
    _gmail(monkeypatch, sends)
    owner = await _owner(db_session, "replied@reply.test")
    goal_id = await goal_id_for(db_session, owner)
    person_id = await _contact(db_session, owner, "replied.com")
    await agent_sending.send_approved(
        db_session,
        user_id=owner,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=0,
        subject="Hello",
        body="b",
    )

    async def mailbox(access_token):
        return "me@mine.com"

    monkeypatch.setattr(reply_tracking.gmail_api, "mailbox_address", mailbox)
    _thread(monkeypatch, 200, ["me@mine.com", "ceo@replied.com"])

    found = await reply_tracking.check_replies(db_session, user_id=owner)

    assert found == 1
    person = await db_session.get(Person, person_id)
    company = await db_session.scalar(
        select(Company).where(Company.primary_contact_id == person_id)
    )
    assert person.stage == "replied" and company.stage == "responded"
    assert await reply_tracking.check_replies(db_session, user_id=owner) == 0  # once only


def test_old_threads_are_checked_less_often_than_fresh_ones():
    from app.services.reply_tracking import due

    now = datetime(2026, 12, 16, 5, 5, tzinfo=UTC)  # a :05 run
    assert due(now - timedelta(days=1), now)  # fresh: every run
    assert due(now - timedelta(days=5), datetime(2026, 12, 16, 6, 5, tzinfo=UTC))
    assert not due(now - timedelta(days=5), datetime(2026, 12, 16, 7, 5, tzinfo=UTC))
    assert not due(now - timedelta(days=5), datetime(2026, 12, 16, 6, 35, tzinfo=UTC))
    assert due(now - timedelta(days=30), datetime(2026, 12, 16, 6, 5, tzinfo=UTC))
    assert not due(now - timedelta(days=30), datetime(2026, 12, 16, 12, 5, tzinfo=UTC))


async def test_the_cron_hands_each_user_to_its_own_job_instead_of_looping_inline(
    db_session, monkeypatch
):
    from app.jobs import check_replies as job
    from app.services import reply_tracking
    from tests.career_arc_builders import FakeRedis

    sends: list[dict] = []
    _gmail(monkeypatch, sends)
    queue = FakeRedis()
    monkeypatch.setattr(job, "get_arq_pool", lambda: queue)
    owners = []
    for name in ("one", "two"):
        owner = await _owner(db_session, f"{name}@fan.test")
        goal_id = await goal_id_for(db_session, owner)
        person_id = await _contact(db_session, owner, f"{name}.com")
        await agent_sending.send_approved(
            db_session,
            user_id=owner,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=0,
            subject="Hello",
            body="b",
        )
        owners.append(owner)

    assert set(await reply_tracking.users_to_check(db_session)) == set(owners)
    queued = await job.fan_out(db_session)

    assert queued == 2
    assert {args[0] for fn, args in queue.enqueued if fn == "check_user_replies_job"} == {
        str(o) for o in owners
    }
