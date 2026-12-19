"""Sender protection: each rule refuses and allows, against the real test
database for the ledger and people, with a fake clock for time."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import update

from app.core.errors import AppError
from app.core.settings import settings
from app.models.contact_ledger import ContactLedger
from app.models.person import Person
from app.services import outreach as outreach_service
from app.services import send_guard, sender_domain
from tests.goal_helpers import goal_for
from tests.helpers import make_user

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


async def _user(db, email):
    user_id = await make_user(db, email)
    goal = await goal_for(db, user_id, "job_seeker")
    return user_id, goal.id


def _ledger(db, user_id, goal_id, *, ago: timedelta, email="x@acme.io"):
    db.add(ContactLedger(user_id=user_id, goal_id=goal_id, email=email, sent_at=NOW - ago))


async def _send(db, user_id, goal_id, *, email="new@acme.io", **kw):
    return await send_guard.check_and_record(
        db,
        user_id=user_id,
        goal_id=goal_id,
        email=email,
        email_status=kw.pop("email_status", "verified"),
        body=kw.pop("body", "Hello"),
        now=kw.pop("now", NOW),
        **kw,
    )


async def _code(coro) -> str:
    with pytest.raises(AppError) as error:
        await coro
    return error.value.code


# --- email trust ------------------------------------------------------------------


@pytest.mark.parametrize("status", ["published", "verified"])
def test_trusted_addresses_pass(status):
    send_guard.check_message(email_status=status, body="", sequence_index=0, allow_risky=False)


@pytest.mark.parametrize("status", ["accept_all", "unverified", "unknown", None])
def test_risky_addresses_need_allow_risky(status):
    with pytest.raises(AppError) as error:
        send_guard.check_message(email_status=status, body="", sequence_index=0, allow_risky=False)
    assert error.value.code == "email_not_trusted" and error.value.details["can_send_anyway"]
    send_guard.check_message(email_status=status, body="", sequence_index=0, allow_risky=True)


@pytest.mark.parametrize(
    ("status", "code"), [("guessed", "email_not_trusted"), ("bounced", "email_bounced")]
)
def test_guessed_and_bounced_are_always_refused(status, code):
    with pytest.raises(AppError) as error:
        send_guard.check_message(email_status=status, body="", sequence_index=0, allow_risky=True)
    assert error.value.code == code


def test_the_trust_gate_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(settings, "send_trust_gate_enabled", False)
    send_guard.check_message(email_status="guessed", body="", sequence_index=0, allow_risky=False)


# --- links and follow-ups ---------------------------------------------------------------


def test_one_link_is_fine_two_are_refused():
    one = "See https://acme.io/demo for more."
    send_guard.check_message(email_status="verified", body=one, sequence_index=0, allow_risky=False)
    with pytest.raises(AppError) as error:
        send_guard.check_message(
            email_status="verified",
            body=one + " And www.acme.io/pricing.",
            sequence_index=0,
            allow_risky=False,
        )
    assert (error.value.code, error.value.status_code) == ("too_many_links", 422)


def test_three_follow_ups_then_no_more():
    for step in (0, 1, 2, 3):
        send_guard.check_message(
            email_status="verified", body="", sequence_index=step, allow_risky=False
        )
    with pytest.raises(AppError) as error:
        send_guard.check_message(
            email_status="verified", body="", sequence_index=4, allow_risky=False
        )
    assert (error.value.code, error.value.status_code) == ("followup_limit", 422)


# --- slow start -------------------------------------------------------------------------


@pytest.mark.parametrize(("days", "cap"), [(0, 10), (6, 10), (7, 20), (13, 20), (14, 30)])
def test_the_daily_cap_grows_with_days_since_the_first_send(days, cap):
    assert send_guard.daily_cap(NOW - timedelta(days=days), NOW) == cap


def test_no_send_yet_is_day_0():
    assert send_guard.daily_cap(None, NOW) == 10


async def test_the_11th_send_on_day_1_is_refused(db_session, monkeypatch):
    monkeypatch.setattr(settings, "send_min_gap_seconds", 0)
    user_id, goal_id = await _user(db_session, "ramp@guard.test")
    for n in range(10):
        _ledger(db_session, user_id, goal_id, ago=timedelta(hours=10 - n), email=f"p{n}@acme.io")
    await db_session.flush()

    assert await _code(_send(db_session, user_id, goal_id)) == "send_cap_reached"


async def test_a_sender_past_two_weeks_gets_the_full_cap(db_session, monkeypatch):
    monkeypatch.setattr(settings, "send_min_gap_seconds", 0)
    user_id, goal_id = await _user(db_session, "full@guard.test")
    _ledger(db_session, user_id, goal_id, ago=timedelta(days=20), email="old@acme.io")
    for n in range(10):
        _ledger(db_session, user_id, goal_id, ago=timedelta(hours=10 - n), email=f"p{n}@acme.io")
    await db_session.flush()

    assert await _send(db_session, user_id, goal_id)


# --- gap ----------------------------------------------------------------------------


async def test_a_send_too_soon_is_refused_with_the_wait(db_session):
    user_id, goal_id = await _user(db_session, "gap@guard.test")
    _ledger(db_session, user_id, goal_id, ago=timedelta(seconds=30))
    await db_session.flush()

    with pytest.raises(AppError) as error:
        await _send(db_session, user_id, goal_id)

    assert (error.value.code, error.value.status_code) == ("send_too_soon", 429)
    assert error.value.details["retry_after_seconds"] == 90


async def test_after_the_gap_it_sends(db_session):
    user_id, goal_id = await _user(db_session, "gapok@guard.test")
    _ledger(db_session, user_id, goal_id, ago=timedelta(seconds=121))
    await db_session.flush()

    assert await _send(db_session, user_id, goal_id)


# --- bounce brake -----------------------------------------------------------------------


async def _bounced_people(db, user_id, goal_id, emails, *, days_ago: float):
    from app.db import people as people_db
    from app.schemas.dossier import Person as Found
    from app.schemas.dossier import PersonRole

    company_id = (await goal_company(db, user_id, goal_id)).id
    found = [
        Found(name=f"P {n}", role_category=PersonRole.employee, email=e, source="team-page")
        for n, e in enumerate(emails)
    ]
    rows = await people_db.upsert_people(
        db, user_id=user_id, goal_id=goal_id, company_id=company_id, people=found
    )
    await db.execute(
        update(Person)
        .where(Person.id.in_([r.id for r in rows]))
        .values(outcome="bounced", outcome_at=NOW - timedelta(days=days_ago))
    )


async def goal_company(db, user_id, goal_id):
    from app.db import companies as companies_db

    return await companies_db.upsert_company(
        db, user_id=user_id, goal_id=goal_id, domain="acme.io", values={}
    )


@pytest.mark.parametrize(
    ("bounced", "days_ago", "refused"), [(2, 6.9, True), (1, 1, False), (2, 7.1, False)]
)
async def test_two_recent_bounces_pause_sending(
    db_session, monkeypatch, bounced, days_ago, refused
):
    monkeypatch.setattr(settings, "send_min_gap_seconds", 0)
    user_id, goal_id = await _user(db_session, f"bounce{bounced}{days_ago}@guard.test")
    emails = [f"b{n}@acme.io" for n in range(bounced)]
    for n, email in enumerate(emails):
        _ledger(db_session, user_id, goal_id, ago=timedelta(days=8, minutes=n), email=email)
    await _bounced_people(db_session, user_id, goal_id, emails, days_ago=days_ago)
    await db_session.flush()

    if refused:
        assert await _code(_send(db_session, user_id, goal_id)) == "send_paused_bounces"
    else:
        assert await _send(db_session, user_id, goal_id)


async def test_bounces_outside_the_last_20_sends_do_not_count(db_session, monkeypatch):
    monkeypatch.setattr(settings, "send_min_gap_seconds", 0)
    monkeypatch.setattr(settings, "send_daily_cap", 100)
    user_id, goal_id = await _user(db_session, "window@guard.test")
    emails = ["b0@acme.io", "b1@acme.io"]
    for n, email in enumerate(emails):
        _ledger(db_session, user_id, goal_id, ago=timedelta(days=30, minutes=n), email=email)
    for n in range(20):
        _ledger(
            db_session, user_id, goal_id, ago=timedelta(days=25, minutes=n), email=f"ok{n}@x.io"
        )
    await _bounced_people(db_session, user_id, goal_id, emails, days_ago=1)
    await db_session.flush()

    assert await _send(db_session, user_id, goal_id)


# --- similarity and the opt-out line ----------------------------------------------


def test_similar_bodies_are_flagged():
    sent = "Hi Ana, I saw your talk on payments at the fintech summit and loved the part on risk."
    assert outreach_service.similarity(sent, sent.replace("Ana", "Bo")) >= 0.5
    assert outreach_service.similarity(sent, sent) == 1.0
    assert outreach_service.similarity(sent, "A completely different email about hiring.") == 0.0


def test_the_opt_out_line_is_added_once():
    body = outreach_service.with_opt_out("Hello")
    assert body.endswith(outreach_service.OPT_OUT_LINE)
    assert outreach_service.with_opt_out(body) == body


# --- domain check ------------------------------------------------------------------------


def _dns(records: dict[str, list[str]]):
    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.params["name"]
        answers = [{"type": 16, "data": f'"{r}"'} for r in records.get(name, [])]
        return httpx.Response(200, json={"Answer": answers})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_a_gmail_address_is_managed_by_google(monkeypatch):
    def no_network():
        raise AssertionError("no DNS lookup for gmail.com")

    monkeypatch.setattr(sender_domain, "get_client", no_network)

    result = await sender_domain.check("me@gmail.com")

    assert result["managed_by_google"] is True and result["checks"] == {}


async def test_a_domain_with_everything_set_up(monkeypatch):
    client = _dns(
        {
            "acme.io": ["v=spf1 include:_spf.google.com ~all"],
            "_dmarc.acme.io": ["v=DMARC1; p=none"],
            "google._domainkey.acme.io": ["v=DKIM1; k=rsa; p=abc"],
        }
    )
    monkeypatch.setattr(sender_domain, "get_client", lambda: client)

    result = await sender_domain.check("me@acme.io")

    assert {k: v["status"] for k, v in result["checks"].items()} == {
        "spf": "ok",
        "dmarc": "ok",
        "dkim": "ok",
    }


async def test_missing_records_are_named(monkeypatch):
    client = _dns({"acme.io": ["v=spf1 include:mailgun.org ~all"]})
    monkeypatch.setattr(sender_domain, "get_client", lambda: client)

    result = await sender_domain.check("me@acme.io")

    assert {k: v["status"] for k, v in result["checks"].items()} == {
        "spf": "missing",
        "dmarc": "missing",
        "dkim": "missing",
    }
    assert "_spf.google.com" in result["checks"]["spf"]["message"]


async def test_dns_that_does_not_answer_is_unknown(monkeypatch):
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow")

    client = httpx.AsyncClient(transport=httpx.MockTransport(fail))
    monkeypatch.setattr(sender_domain, "get_client", lambda: client)

    result = await sender_domain.check("me@acme.io")

    assert all(v["status"] == "unknown" for v in result["checks"].values())
