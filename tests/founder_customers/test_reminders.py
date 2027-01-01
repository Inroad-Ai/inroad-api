"""Reminders and notifications through the routes. The database is real."""

# ruff: noqa: F811 - the imported fixture is used by name
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import update

from app.journeys.founder import reminders
from app.journeys.founder import service as founder_service
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.models.founder_result import FounderResult
from tests.founder_customers.test_meetings import _setup
from tests.founder_customers.test_outreach import CUSTOMER
from tests.founder_customers.test_replies import api  # noqa: F401 - fixture
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio


def _in(days: int) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


async def test_a_reminder_is_set_changed_done_and_removed(db_session, api):
    _, _, person_id, base, _ = await _setup(db_session, api, "remind@founder.test")

    made = await api.post(
        f"{base}/reminders",
        json={"person_id": str(person_id), "note": "  Write again  ", "due_at": _in(3)},
    )
    free = await api.post(f"{base}/reminders", json={"note": "Check prices", "due_at": _in(1)})

    assert made.status_code == 201 and free.status_code == 201
    assert made.json()["company"] == CUSTOMER["name"] and made.json()["note"] == "Write again"
    assert [r["note"] for r in (await api.get(f"{base}/reminders")).json()] == [
        "Check prices",
        "Write again",
    ]
    at = f"{base}/reminders/{made.json()['id']}"
    done = await api.patch(at, json={"done": True})
    assert done.status_code == 200 and done.json()["done_at"]
    back = await api.patch(at, json={"done": False, "note": "Call them"})
    assert back.json()["done_at"] is None and back.json()["note"] == "Call them"
    assert (await api.patch(at, json={})).status_code == 422
    assert (await api.delete(at)).status_code == 204
    assert (await api.delete(at)).status_code == 404


async def test_bad_reminders_are_refused(db_session, api):
    _, _, _, base, _ = await _setup(db_session, api, "remind-bad@founder.test")

    blank = await api.post(f"{base}/reminders", json={"note": "   ", "due_at": _in(1)})
    no_zone = await api.post(
        f"{base}/reminders", json={"note": "x", "due_at": "2027-01-01T09:00:00"}
    )
    stranger = await api.post(
        f"{base}/reminders", json={"note": "x", "due_at": _in(1), "person_id": str(uuid4())}
    )

    assert blank.status_code == 422 and no_zone.status_code == 422
    assert stranger.status_code == 404


async def test_another_user_sees_nothing(db_session, api):
    _, _, _, base, _ = await _setup(db_session, api, "remind-own@founder.test")
    made = await api.post(f"{base}/reminders", json={"note": "Mine", "due_at": _in(1)})
    api.sign_in(await make_user(db_session, "remind-other@founder.test"))

    for response in (
        await api.get(f"{base}/reminders"),
        await api.post(f"{base}/reminders", json={"note": "x", "due_at": _in(1)}),
        await api.patch(f"{base}/reminders/{made.json()['id']}", json={"done": True}),
        await api.delete(f"{base}/reminders/{made.json()['id']}"),
        await api.get(f"{base}/notifications"),
        await api.post(f"{base}/notifications/read"),
        await api.put(f"{base}/notifications/settings", json={"muted": []}),
    ):
        assert response.status_code == 404


async def test_notifications_come_from_what_happened(db_session, api):
    _, _, person_id, base, at = await _setup(db_session, api, "notices@founder.test")
    await db_session.execute(
        update(Person)
        .where(Person.id == person_id)
        .values(stage="replied", replied_at=datetime.now(UTC) - timedelta(hours=1))
    )
    await api.put(f"{at}/meeting", json={"starts_at": _in(2)})
    await api.post(f"{base}/reminders", json={"note": "Now due", "due_at": _in(-1)})
    await api.post(f"{base}/reminders", json={"note": "Later", "due_at": _in(5)})

    page = (await api.get(f"{base}/notifications")).json()

    assert sorted(n["kind"] for n in page["items"]) == ["call", "reminder", "reply"]
    assert page["unread_count"] == 3
    assert [n["kind"] for n in page["upcoming"]] == ["call", "reminder"]

    read = (await api.post(f"{base}/notifications/read")).json()
    assert read["unread_count"] == 0 and len(read["items"]) == 3

    quiet = (await api.put(f"{base}/notifications/settings", json={"muted": ["everything"]})).json()
    assert [n["kind"] for n in quiet["items"]] == ["reply"] and quiet["muted"] == ["everything"]
    bad = await api.put(f"{base}/notifications/settings", json={"muted": ["weekend"]})
    assert bad.status_code == 422


async def test_a_finished_search_is_news(db_session, api):
    user_id, goal, _, base, _ = await _setup(db_session, api, "notice-search@founder.test")
    product = await founder_service.list_products(db_session, user_id=user_id, goal_id=goal.id)
    product_id = product.items[0].id
    run = PipelineRun(
        user_id=user_id,
        goal_id=goal.id,
        kind="founder_customers",
        subject=str(product_id),
        status="completed",
        finished_at=datetime.now(UTC),
        params={},
    )
    db_session.add(run)
    await db_session.flush()
    db_session.add(
        FounderResult(user_id=user_id, pipeline_run_id=run.id, result={"customers": [{}, {}]})
    )
    await db_session.commit()

    items = (await api.get(f"{base}/notifications")).json()["items"]

    assert [n["title"] for n in items] == ["Search finished: 2 companies found"]


@pytest.mark.parametrize(
    ("ask", "result", "title", "href"),
    [
        ({}, {"customers": [{}, {"checked": False}]}, "1 company found", "/companies"),
        ({}, {"customers": [{"checked": False}]}, "no company fits yet", "/companies"),
        ({"task": "competitors"}, {"competitors": [{}, {}]}, "2 competitors found", None),
        ({"task": "investors"}, {}, "no new investor", None),
    ],
)
def test_a_finished_search_says_what_it_was_for(ask, result, title, href):
    run = PipelineRun(params={"ask": ask})

    words, page = reminders._search_words(run, result)

    assert words == f"Search finished: {title}"
    assert page == (href or f"/companies/{ask['task']}")


def test_a_check_says_how_many_joined():
    asked = [{"kind": "company", "name": n, "customer_type": "t"} for n in ("Acme", "Globex")]
    run = PipelineRun(params={"ask": {"task": "check", "check": asked}})

    words, _ = reminders._search_words(run, {"customers": [{"name": "Acme"}]})

    assert words == "2 checked: 1 company joined your list"
