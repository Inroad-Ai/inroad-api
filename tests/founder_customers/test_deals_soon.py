"""Why they said no, what a yes taught, and sending an answer. The mail provider
is a fake; the database is real."""

# ruff: noqa: F811 - the imported fixture is used by name
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.errors import AppError
from app.models.contact_ledger import ContactLedger
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.pipelines.founder_customers.models.founder_sent_reply import FounderSentReply
from app.pipelines.founder_customers.services import learnt
from app.services.connectors import connections, gmail_api
from tests.founder_customers.test_meetings import _setup
from tests.founder_customers.test_replies import api  # noqa: F401 - fixture

pytestmark = pytest.mark.asyncio


async def test_the_reason_for_a_no_is_saved_kept_and_cleared(db_session, api):
    _, _, _, base, at = await _setup(db_session, api, "lost-reason@founder.test")

    async def put(**body):
        return (await api.put(f"{at}/result", json=body)).json()["deal"]["lost_reason"]

    assert await put(result="no", reason="  No budget   this year ") == "No budget this year"
    assert (await api.get(f"{base}/calls")).json()[0]["lost_reason"] == "No budget this year"
    assert await put(result="no") == "No budget this year"
    assert await put(result="no", reason="") is None
    await put(result="no", reason="Not the right time")
    assert await put(result="not_yet", reason="ignored") is None
    assert (await api.put(f"{at}/result", json={"result": "no", "reason": "x" * 201})).status_code


async def test_a_yes_brings_what_we_learnt(db_session, api):
    _, _, person_id, _, at = await _setup(db_session, api, "learnt@founder.test")
    person = await db_session.get(Person, person_id)
    person.contacted_at = datetime.now(UTC) - timedelta(days=4)
    person.replied_at = datetime.now(UTC)
    await db_session.commit()
    await api.put(f"{at}/meeting", json={"starts_at": datetime.now(UTC).isoformat()})
    await api.put(
        f"{at}/meeting/outcome",
        json={
            "notes": "Refunds are a big problem.",
            "promises": [],
            "remember": [{"title": "Refunds matter", "detail": None}],
        },
    )
    assert (await api.get(f"{at}/call")).json()["learnt"] is None

    page = (await api.put(f"{at}/result", json={"result": "won"})).json()

    found = page["learnt"]
    assert found["mattered"] == [{"title": "Refunds matter", "detail": None}]
    assert found["why_chosen"] and found["has_notes"] is True
    [kind] = found["kinds"]
    assert (kind["written"], kind["answered"], kind["said_yes"]) == (1, 1, 1)
    assert kind["days_to_answer"] == 4


async def test_kinds_are_counted_and_the_ones_saying_yes_come_first():
    now = datetime.now(UTC)
    row = learnt.Written
    result = learnt.by_kind(
        [
            row("Hotels", now - timedelta(days=9), now, False),
            row("Hotels", now, None, False),
            row("Shops", now - timedelta(days=4), now, True),
        ]
    )

    assert [(r.kind, r.written, r.answered, r.days_to_answer) for r in result] == [
        ("Shops", 1, 1, 4),
        ("Hotels", 2, 1, 9),
    ]


class Gmail:
    def __init__(self, error: AppError | None = None) -> None:
        self.sent: list[dict] = []
        self.error = error

    async def send(self, token, **message):
        self.sent.append(message)
        if self.error:
            raise self.error
        return gmail_api.GmailSend(message_id="m-1", thread_id=message["thread_id"] or "t-new")


def _gmail(monkeypatch, error: AppError | None = None, token: str | None = "access") -> Gmail:
    fake = Gmail(error)

    async def access(db, *, user_id, provider):
        return token

    monkeypatch.setattr(connections, "get_valid_oauth_access_token", access)
    monkeypatch.setattr(gmail_api, "send_message", fake.send)
    return fake


async def _answering(db_session, api, email: str, status: str = "published"):
    user_id, goal, person_id, base, _ = await _setup(db_session, api, email)
    person = await db_session.get(Person, person_id)
    person.email, person.email_status, person.stage = "maya@acme.com", status, "replied"
    db_session.add(
        OutreachDraft(
            user_id=user_id,
            goal_id=goal.id,
            person_id=person_id,
            channel="email",
            subject="Your refunds",
            body="Hello",
            sent_at=datetime.now(UTC) - timedelta(days=2),
            gmail_thread_id="t-1",
        )
    )
    await db_session.commit()
    return user_id, person_id, f"{base}/outreach/{person_id}/reply/send"


async def _ledger(db_session, user_id) -> int:
    return await db_session.scalar(
        select(func.count()).select_from(ContactLedger).where(ContactLedger.user_id == user_id)
    )


async def test_the_answer_goes_once_in_the_same_thread(db_session, api, monkeypatch):
    user_id, person_id, url = await _answering(db_session, api, "send-reply@founder.test")
    gmail = _gmail(monkeypatch)

    first = await api.post(url, json={"text": "Yes, it works with Zendesk."})
    again = await api.post(url, json={"text": "Yes,  it works with Zendesk."})

    assert first.status_code == 200 and first.json()["to"] == "maya@acme.com"
    assert gmail.sent == [
        {
            "to": "maya@acme.com",
            "subject": "Re: Your refunds",
            "body": "Yes, it works with Zendesk.",
            "thread_id": "t-1",
        }
    ]
    assert again.status_code == 409 and again.json()["error"]["code"] == "outreach_already_sent"
    assert await _ledger(db_session, user_id) == 1


async def test_the_send_guard_still_refuses(db_session, api, monkeypatch):
    user_id, _, url = await _answering(
        db_session, api, "guard-reply@founder.test", status="unverified"
    )
    gmail = _gmail(monkeypatch)

    unchecked = await api.post(url, json={"text": "Hi"})
    links = await api.post(url, json={"text": "https://a.com https://b.com", "allow_risky": True})
    blank = await api.post(url, json={"text": "   "})

    assert unchecked.json()["error"]["code"] == "email_not_trusted"
    assert links.json()["error"]["code"] == "too_many_links"
    assert blank.status_code == 422
    assert gmail.sent == [] and await _ledger(db_session, user_id) == 0
    assert (await api.post(url, json={"text": "Hi", "allow_risky": True})).status_code == 200


async def test_without_gmail_nothing_is_sent(db_session, api, monkeypatch):
    _, _, url = await _answering(db_session, api, "no-gmail-reply@founder.test")
    gmail = _gmail(monkeypatch, token=None)

    refused = await api.post(url, json={"text": "Hi"})

    assert refused.json()["error"]["code"] == "gmail_not_connected" and gmail.sent == []


@pytest.mark.parametrize(("code", "kept"), [("gmail_send_failed", 0), ("gmail_unreachable", 1)])
async def test_a_failed_send_is_only_remembered_when_it_may_have_gone(
    db_session, api, monkeypatch, code, kept
):
    user_id, person_id, url = await _answering(db_session, api, f"{code}@founder.test")
    _gmail(monkeypatch, error=AppError(code, "No", status_code=502))

    assert (await api.post(url, json={"text": "Hi"})).status_code == 502

    records = await db_session.scalar(
        select(func.count())
        .select_from(FounderSentReply)
        .where(FounderSentReply.person_id == person_id)
    )
    assert records == kept and await _ledger(db_session, user_id) == kept
