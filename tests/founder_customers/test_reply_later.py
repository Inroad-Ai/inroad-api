"""Sending an answer later, and new companies as news. The mail provider is a
fake; the database is real."""

# ruff: noqa: F811 - the imported fixtures are used by name
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.core.errors import AppError
from app.goals import service as goals_service
from app.journeys.founder import reply_schedule, service
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.models.founder_scheduled_reply import FounderScheduledReply
from app.pipelines.founder_customers.models.founder_search_setting import FounderAlert
from app.services.connectors import gmail_api
from app.services.connectors.gmail_api import ThreadActivity
from tests.founder_customers.test_deals_soon import _answering, _gmail, _ledger
from tests.founder_customers.test_meetings import _setup
from tests.founder_customers.test_replies import api  # noqa: F401 - fixture
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio


def _thread(monkeypatch, activity: ThreadActivity | None = None) -> dict:
    state = {"activity": activity or ThreadActivity()}

    async def read(token, **_):
        return state["activity"]

    async def own(token):
        return "me@founder.test"

    monkeypatch.setattr(gmail_api, "thread_activity", read)
    monkeypatch.setattr(gmail_api, "mailbox_address", own)
    return state


async def _scheduled(db_session, api, monkeypatch, email: str, error: AppError | None = None):
    user_id, person_id, send_url = await _answering(db_session, api, email)
    await db_session.execute(
        update(Person).where(Person.id == person_id).values(replied_at=datetime.now(UTC))
    )
    await db_session.commit()
    gmail = _gmail(monkeypatch, error=error)
    thread = _thread(monkeypatch)
    url = send_url.replace("/send", "/scheduled")
    at = datetime.now(UTC) + timedelta(hours=1)
    made = await api.put(url, json={"text": "Yes, it works.", "send_at": at.isoformat()})
    assert made.status_code == 200 and made.json()["watched"] is True
    return user_id, person_id, url, send_url, gmail, thread, at + timedelta(minutes=1)


async def test_it_goes_once_when_due(db_session, api, monkeypatch):
    user_id, _, url, _, gmail, _, due = await _scheduled(
        db_session, api, monkeypatch, "later@founder.test"
    )

    assert await reply_schedule.send_due(db_session, user_id=user_id) is False
    assert user_id not in await reply_schedule.users_due(db_session)
    assert await reply_schedule.send_due(db_session, user_id=user_id, now=due) is True
    assert await reply_schedule.send_due(db_session, user_id=user_id, now=due) is False

    assert [m["body"] for m in gmail.sent] == ["Yes, it works."]
    assert gmail.sent[0]["thread_id"] == "t-1"
    assert (await api.get(url)).json() is None and await _ledger(db_session, user_id) == 1


async def test_cancel_and_send_now_take_the_waiting_one_back(db_session, api, monkeypatch):
    user_id, _, url, send_url, gmail, _, due = await _scheduled(
        db_session, api, monkeypatch, "later-cancel@founder.test"
    )

    assert (await api.delete(url)).status_code == 204
    assert (await api.delete(url)).status_code == 409
    later = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    await api.put(url, json={"text": "Second try", "send_at": later})
    assert (await api.post(send_url, json={"text": "Now instead"})).status_code == 200

    assert (await api.get(url)).json() is None
    assert await reply_schedule.send_due(db_session, user_id=user_id, now=due) is False
    assert [m["body"] for m in gmail.sent] == ["Now instead"]


@pytest.mark.parametrize(
    ("activity", "reason"),
    [
        (ThreadActivity(replied=True), reply_schedule.WROTE_AGAIN),
        (ThreadActivity(answered=True), reply_schedule.YOU_WROTE),
        (None, reply_schedule.UNCHECKED),
    ],
)
async def test_it_stops_when_something_happened_meanwhile(
    db_session, api, monkeypatch, activity, reason
):
    user_id, _, url, _, gmail, thread, due = await _scheduled(
        db_session, api, monkeypatch, f"later-{uuid4().hex[:8]}@founder.test"
    )
    thread["activity"] = activity

    assert await reply_schedule.send_due(db_session, user_id=user_id, now=due) is False

    left = (await api.get(url)).json()
    assert left["send_at"] is None and left["error"] == reason and gmail.sent == []
    page = (await api.get(f"{url.split('/outreach/')[0]}/notifications")).json()
    assert any("was not sent" in n["title"] for n in page["items"])


async def test_an_unconfirmed_send_is_not_repeated(db_session, api, monkeypatch):
    user_id, _, url, _, gmail, _, due = await _scheduled(
        db_session,
        api,
        monkeypatch,
        "later-lost@founder.test",
        error=AppError("gmail_unreachable", "No", status_code=504),
    )

    await reply_schedule.send_due(db_session, user_id=user_id, now=due)
    await reply_schedule.send_due(db_session, user_id=user_id, now=due)

    assert len(gmail.sent) == 1
    assert "Sent folder" in (await api.get(url)).json()["error"]


async def test_bad_requests_are_refused(db_session, api, monkeypatch):
    _, _, url, _, _, thread, _ = await _scheduled(
        db_session, api, monkeypatch, "later-bad@founder.test"
    )
    soon = (datetime.now(UTC) + timedelta(hours=1)).isoformat()

    past = await api.put(url, json={"text": "Hi", "send_at": datetime.now(UTC).isoformat()})
    no_zone = await api.put(url, json={"text": "Hi", "send_at": "2027-01-01T09:00:00"})
    thread["activity"] = None
    blind = await api.put(url, json={"text": "Hi", "send_at": soon})
    api.sign_in(await make_user(db_session, "later-other@founder.test"))

    assert past.status_code == 422 and no_zone.status_code == 422
    assert blind.json()["error"]["code"] == "reply_check_unavailable"
    assert (await api.get(url)).status_code == 404
    assert (await api.delete(url)).status_code == 404
    rows = (await db_session.scalars(select(FounderScheduledReply.body))).all()
    assert "Yes, it works." in rows


async def test_new_companies_are_news_once(db_session, api):
    user_id, goal, _, base, _ = await _setup(db_session, api, "news-alert@founder.test")
    product = (await service.list_products(db_session, user_id=user_id, goal_id=goal.id)).items[0]
    run = PipelineRun(
        user_id=user_id,
        goal_id=goal.id,
        kind="founder_customers",
        subject=str(product.id),
        status="completed",
        finished_at=datetime.now(UTC),
        params={},
    )
    db_session.add(run)
    await db_session.flush()
    db_session.add(
        FounderAlert(
            user_id=user_id,
            goal_id=goal.id,
            product_id=product.id,
            run_id=run.id,
            found=5,
            names=["Acme", "Bolt", "Core", "Dune", "Echo"],
        )
    )
    await db_session.commit()

    page = (await api.get(f"{base}/notifications")).json()

    [news] = page["items"]
    assert news["title"] == "New companies found" and news["href"] == "/companies"
    assert news["detail"].endswith("Acme, Bolt, Core and 2 more")
    assert page["unread_count"] == 1


async def test_it_waits_while_the_goal_is_paused_and_goes_after(db_session, api, monkeypatch):
    user_id, person_id, url, _, gmail, _, due = await _scheduled(
        db_session, api, monkeypatch, "later-held@founder.test"
    )
    goal_id = await db_session.scalar(
        select(FounderScheduledReply.goal_id).where(FounderScheduledReply.person_id == person_id)
    )
    await goals_service.pause_goal(db_session, user_id=user_id, goal_id=goal_id)

    late = due + timedelta(days=3)
    assert await reply_schedule.send_due(db_session, user_id=user_id, now=late) is False
    assert gmail.sent == [] and (await api.get(url)).json()["error"] is None
    again = {"text": "Another", "send_at": (due + timedelta(hours=1)).isoformat()}
    assert (await api.put(url, json=again)).status_code == 409

    # It missed its time while it waited.
    await db_session.execute(
        update(FounderScheduledReply)
        .where(FounderScheduledReply.person_id == person_id)
        .values(scheduled_for=datetime.now(UTC) - timedelta(days=3))
    )
    await goals_service.resume_goal(db_session, user_id=user_id, goal_id=goal_id)
    at = datetime.fromisoformat((await api.get(url)).json()["send_at"])
    assert at > datetime.now(UTC) + timedelta(minutes=9)
    assert await reply_schedule.send_due(db_session, user_id=user_id, now=at) is True
    assert [m["body"] for m in gmail.sent] == ["Yes, it works."]
