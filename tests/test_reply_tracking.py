"""Replies end a thread: a follow-up goes into the first message's Gmail
thread, and a reply there (read from headers only, never bodies) marks the
person as replied so no more follow-ups are offered."""

from __future__ import annotations

import httpx
from sqlalchemy import select

from app.core.settings import settings
from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.services import agent_sending, reply_tracking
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


def _thread(monkeypatch, status: int, senders: list[str]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "format=metadata" in str(request.url)
        messages = [{"payload": {"headers": [{"name": "From", "value": s}]}} for s in senders]
        return httpx.Response(status, json={"messages": messages})

    monkeypatch.setattr(
        gmail_api, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


async def test_a_thread_counts_as_replied_when_someone_else_wrote_in_it(monkeypatch):
    _thread(monkeypatch, 200, ["Me <me@mine.com>", "Ana <ana@clinic.com>"])
    assert await gmail_api.thread_replied("t", thread_id="x", own_address="me@mine.com") is True
    _thread(monkeypatch, 200, ["Me <me@mine.com>"])
    assert await gmail_api.thread_replied("t", thread_id="x", own_address="me@mine.com") is False
    _thread(monkeypatch, 403, [])  # connected before reply tracking: no permission to look
    assert await gmail_api.thread_replied("t", thread_id="x", own_address="me@mine.com") is None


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
    from datetime import UTC, datetime, timedelta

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
