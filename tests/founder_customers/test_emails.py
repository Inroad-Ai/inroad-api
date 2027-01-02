# ruff: noqa: F811 - pytest fixtures are imported by name, then taken as arguments
"""The founder's emails: an answer right away, a summary each morning and the
report on Fridays, each only once and only while the founder wants it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from app.core.settings import settings
from app.journeys.founder import emails, reminders
from app.models.user import User
from app.pipelines.founder_customers.schemas.reminders import (
    FounderNotice,
    FounderNoticeSettingsIn,
    FounderReminderIn,
)
from app.services import email as email_service
from tests.founder_customers.test_runs import _goal, queue  # noqa: F401
from tests.helpers import make_user

# 4 January 2027 is a Monday, 8 January a Friday, 9 January a Saturday.
MONDAY = datetime(2027, 1, 4, 8, 15, tzinfo=UTC)
FRIDAY = datetime(2027, 1, 8, 8, 15, tzinfo=UTC)
SATURDAY = datetime(2027, 1, 9, 8, 15, tzinfo=UTC)


@pytest.fixture
def outbox(monkeypatch) -> list[dict]:
    sent: list[dict] = []

    async def send(*, to: str, subject: str, body: str) -> None:
        sent.append({"to": to, "subject": subject, "body": body})

    monkeypatch.setattr(settings, "founder_email_enabled", True)
    monkeypatch.setattr(email_service, "is_configured", lambda: True)
    monkeypatch.setattr(email_service, "send_email", send)
    return sent


async def _founder(db_session, email: str, *, verified: bool = True):
    user_id = await make_user(db_session, email)
    await db_session.execute(
        update(User)
        .where(User.id == user_id)
        .values(email_verified_at=MONDAY if verified else None)
    )
    await db_session.commit()
    goal = await _goal(db_session, user_id)
    return user_id, goal


async def _remind(db_session, user_id, goal, note: str, due_at: datetime) -> None:
    await reminders.add_reminder(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        body=FounderReminderIn(note=note, due_at=due_at),
    )


async def _choose(db_session, user_id, goal, **choice):
    return await reminders.change_settings(
        db_session, user_id=user_id, goal_id=goal.id, body=FounderNoticeSettingsIn(**choice)
    )


async def test_the_morning_summary_goes_once_with_what_waits(db_session, queue, outbox):
    user_id, goal = await _founder(db_session, "morning@example.com")
    await _remind(db_session, user_id, goal, "Call\nBcc: x@evil.test", MONDAY - timedelta(hours=1))

    assert await emails.send_morning(db_session, now=MONDAY) == 1
    assert await emails.send_morning(db_session, now=MONDAY + timedelta(hours=1)) == 0

    [mail] = outbox
    assert mail["to"] == "morning@example.com"
    assert mail["subject"] == "1 thing for you today"
    assert "- Reminder: Call Bcc: x@evil.test" in mail["body"]
    assert "/notifications" in mail["body"]


async def test_nothing_goes_without_news_a_confirmed_address_or_the_switch(
    db_session, queue, outbox, monkeypatch
):
    await _founder(db_session, "quiet@example.com")
    unsure_id, unsure = await _founder(db_session, "unsure@example.com", verified=False)
    await _remind(db_session, unsure_id, unsure, "Call", MONDAY - timedelta(hours=1))
    muted_id, muted = await _founder(db_session, "muted@example.com")
    await _remind(db_session, muted_id, muted, "Call", MONDAY - timedelta(hours=1))
    await _choose(db_session, muted_id, muted, muted=["everything"])

    await emails.send_morning(db_session, now=MONDAY)
    assert outbox == []
    await _choose(db_session, muted_id, muted, muted=[])
    assert await emails.send_morning(db_session, now=MONDAY + timedelta(hours=4)) == 0
    monkeypatch.setattr(settings, "founder_email_enabled", False)
    assert await emails.send_morning(db_session, now=MONDAY) == 0
    assert outbox == []


async def test_weekends_wait_until_monday_unless_asked_for(db_session, queue, outbox):
    user_id, goal = await _founder(db_session, "weekend@example.com")
    await _remind(db_session, user_id, goal, "Call", MONDAY - timedelta(days=3))

    assert await emails.send_morning(db_session, now=SATURDAY) == 0
    view = await _choose(db_session, user_id, goal, weekends=True)
    assert view.weekends is True and view.muted == []
    assert await emails.send_morning(db_session, now=SATURDAY) == 1


async def test_the_report_goes_on_friday_only_when_asked_for(db_session, queue, outbox):
    user_id, goal = await _founder(db_session, "friday@example.com")

    assert await emails.send_morning(db_session, now=FRIDAY) == 0
    view = await _choose(db_session, user_id, goal, weekly_report=True)
    assert view.weekly_report is True and view.email_available is True
    assert await emails.send_morning(db_session, now=MONDAY) == 0
    assert await emails.send_morning(db_session, now=FRIDAY) == 1
    assert await emails.send_morning(db_session, now=FRIDAY + timedelta(hours=1)) == 0

    [mail] = outbox
    assert mail["subject"] == "Your week on Introlee"
    assert "Companies found: 0" in mail["body"]


async def test_each_answer_is_emailed_once(db_session, queue, outbox, monkeypatch):
    user_id, goal = await _founder(db_session, "answer@example.com")
    answer = FounderNotice(
        key="reply-1",
        kind="reply",
        at=MONDAY,
        title="Priya Raman answered",
        detail="Larkspur Hotels",
        href="/messages/1/reply",
    )

    async def notices(db, *, user_id, goal_id, now):
        return [answer], []

    monkeypatch.setattr(reminders, "_all_notices", notices)
    since = MONDAY - timedelta(minutes=5)

    assert await emails.send_answers(db_session, user_id=user_id, since=since, now=MONDAY) == 1
    assert await emails.send_answers(db_session, user_id=user_id, since=since, now=MONDAY) == 0
    # Already told: the morning summary does not repeat it.
    assert await emails.send_morning(db_session, now=MONDAY) == 0

    [mail] = outbox
    assert mail["subject"] == "Priya Raman answered"
    assert "Priya Raman answered (Larkspur Hotels)." in mail["body"]
    assert "/messages/1/reply" in mail["body"]
