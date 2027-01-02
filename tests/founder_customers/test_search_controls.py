# ruff: noqa: F811 - pytest fixtures are imported by name, then taken as arguments
"""Stopping a search, searching from an example company, searching again on a
schedule, and being told when a later search finds somebody new."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.errors import AppError
from app.core.settings import settings
from app.db import pipeline_run as pipeline_run_db
from app.db import users as users_db
from app.journeys.founder import search_controls, service
from app.main import app
from app.pipelines.founder_customers.db import founder_results as founder_results_db
from app.pipelines.founder_customers.jobs import find_customers as job_module
from app.pipelines.founder_customers.schemas.founder import Customer, FounderResultBody
from app.pipelines.founder_customers.schemas.search_controls import (
    LikeCompanyIn,
    SearchSettingsIn,
)
from app.pipelines.founder_customers.services import founder_runs, live_customers, search_stop
from tests.career_arc_builders import FakeRedis
from tests.founder_customers.test_runs import (
    FOUND,
    SEARCH_ID,
    _first_product,
    _goal,
    _patch_session_factory,
    _search_body,
    _start,
    _use_sourcing,
    queue,  # noqa: F401
)
from tests.helpers import give_credits, make_user

NOW = datetime(2027, 1, 4, 8, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(live_customers, "get_arq_pool", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def no_write_ahead(monkeypatch):
    async def queued(run_id, user_id):
        return None

    monkeypatch.setattr(founder_runs.write_ahead, "queue", queued)


def customer(name: str, rank: int = 1) -> Customer:
    return Customer(
        kind="company",
        name=name,
        url=f"https://{name.lower().replace(' ', '')}.example.com",
        customer_type="moving-to-containers",
        why="Hiring for Docker",
        rank=rank,
        proof=[],
        contact={"route": "none"},
    )


def ids(user_id, goal, run):
    return {"user_id": user_id, "goal_id": goal.id, "product_id": _product_id(run)}


def _product_id(run):
    from uuid import UUID

    return UUID(run.subject)


async def _finish(db_session, user_id, run, *names):
    result = FounderResultBody(customers=[customer(n, i) for i, n in enumerate(names, 1)])
    await founder_runs.save_result(db_session, user_id=user_id, run_id=run.id, result=result)
    await pipeline_run_db.mark_finished(db_session, run_id=run.id, status="completed")


async def test_stopping_keeps_what_was_found_and_ignores_the_rest(db_session, queue):
    user_id = await make_user(db_session, "stop@example.com")
    goal, run = await _start(db_session, user_id)
    await live_customers.save(run.id, [customer("Larkspur")])

    view = await search_controls.stop_search(db_session, run_id=run.id, **ids(user_id, goal, run))

    assert (view.status, view.error_code) == ("completed", "stopped")
    assert [c.name for c in view.customers] == ["Larkspur"]
    with pytest.raises(search_stop.SearchStopped):
        await search_stop.ensure_not_stopped(db_session, run.id)
    # The job finishing later must not replace what the founder kept.
    await founder_runs.save_result(
        db_session,
        user_id=user_id,
        run_id=run.id,
        result=FounderResultBody(customers=[customer("Late One")]),
    )
    stored = await founder_results_db.get_founder_result(
        db_session, user_id=user_id, pipeline_run_id=run.id
    )
    assert [c["name"] for c in stored["customers"]] == ["Larkspur"]


async def test_stopping_an_ended_search_changes_nothing(db_session, queue):
    user_id = await make_user(db_session, "stop-late@example.com")
    goal, run = await _start(db_session, user_id)
    await _finish(db_session, user_id, run, "Larkspur")

    view = await search_controls.stop_search(db_session, run_id=run.id, **ids(user_id, goal, run))

    assert view.error_code is None


async def test_another_user_cannot_stop_or_read_settings(db_session, queue):
    user_id = await make_user(db_session, "owner@example.com")
    other = await make_user(db_session, "other@example.com")
    goal, run = await _start(db_session, user_id)

    with pytest.raises(AppError) as stop:
        await search_controls.stop_search(db_session, run_id=run.id, **ids(other, goal, run))
    with pytest.raises(AppError) as read:
        await search_controls.get_settings(db_session, **ids(other, goal, run))
    assert (stop.value.status_code, read.value.status_code) == (404, 404)


async def test_searching_like_a_company_puts_it_first_in_each_description(db_session, queue):
    user_id = await make_user(db_session, "like@example.com")
    goal = await _goal(db_session, user_id)
    product = await _first_product(db_session, user_id, goal)
    kwargs = {"user_id": user_id, "goal_id": goal.id, "product_id": product.id}

    run = await search_controls.start_like(db_session, company="Larkspur Hotels", **kwargs)

    types = run.params["profile"]["customer_types"]
    assert all(
        t["description"].startswith("The founder would love a customer like Larkspur Hotels.")
        for t in types
    )
    with pytest.raises(AppError) as again:
        await search_controls.start_like(db_session, company="Other", **kwargs)
    assert again.value.code == "search_running"


def test_an_example_company_cannot_be_an_email_address():
    with pytest.raises(ValueError):
        LikeCompanyIn(company="sara@example.com")


async def test_choosing_how_often_and_asking_to_be_told(db_session, queue):
    user_id = await make_user(db_session, "often@example.com")
    goal, run = await _start(db_session, user_id)
    kwargs = ids(user_id, goal, run)

    assert (await search_controls.get_settings(db_session, **kwargs)).frequency == "off"
    told = await search_controls.save_settings(
        db_session, body=SearchSettingsIn(watching=True), now=NOW, **kwargs
    )
    assert (told.frequency, told.next_run_at) == ("weekly", NOW + timedelta(days=7))
    daily = await search_controls.save_settings(
        db_session, body=SearchSettingsIn(frequency="daily"), now=NOW, **kwargs
    )
    assert (daily.next_run_at, daily.watching) == (NOW + timedelta(days=1), True)
    off = await search_controls.save_settings(
        db_session, body=SearchSettingsIn(frequency="off"), now=NOW, **kwargs
    )
    assert (off.next_run_at, off.watching) == (None, True)


async def test_a_due_search_starts_once_and_moves_on(db_session, queue, monkeypatch):
    user_id = await make_user(db_session, "due@example.com")
    goal, run = await _start(db_session, user_id)
    await _finish(db_session, user_id, run, "Larkspur")
    kwargs = ids(user_id, goal, run)
    await search_controls.save_settings(
        db_session, body=SearchSettingsIn(frequency="daily"), now=NOW, **kwargs
    )

    async def signed_in(db, *, since):
        return {user_id}

    monkeypatch.setattr(users_db, "users_signed_in_since", signed_in)

    assert await search_controls.run_due(db_session, now=NOW) == 0
    later = NOW + timedelta(days=1)
    assert await search_controls.run_due(db_session, now=later) == 1
    assert await search_controls.run_due(db_session, now=later) == 0
    settings = await search_controls.get_settings(db_session, **kwargs)
    assert settings.next_run_at == later + timedelta(days=1)


async def test_nobody_away_has_searches_started(db_session, queue, monkeypatch):
    user_id = await make_user(db_session, "away@example.com")
    goal, run = await _start(db_session, user_id)
    await _finish(db_session, user_id, run)
    await search_controls.save_settings(
        db_session,
        body=SearchSettingsIn(frequency="daily"),
        now=NOW,
        **ids(user_id, goal, run),
    )

    async def nobody(db, *, since):
        return set()

    monkeypatch.setattr(users_db, "users_signed_in_since", nobody)

    assert await search_controls.run_due(db_session, now=NOW + timedelta(days=2)) == 0


async def test_a_watched_product_gets_a_notice_only_for_new_companies(db_session, queue):
    user_id = await make_user(db_session, "watch@example.com")
    goal, first = await _start(db_session, user_id)
    kwargs = ids(user_id, goal, first)
    await _finish(db_session, user_id, first, "Larkspur")
    await search_controls.save_settings(db_session, body=SearchSettingsIn(watching=True), **kwargs)

    second = await founder_runs.start_run(
        db_session,
        profile=founder_runs.FounderProfile.model_validate(first.params["profile"]),
        **kwargs,
    )
    await _finish(db_session, user_id, second, "Larkspur", "Harbor Health")

    alerts = await search_controls.list_alerts(db_session, user_id=user_id, goal_id=goal.id)
    assert [(a.run_id, a.found, a.names) for a in alerts.items] == [
        (second.id, 1, ["Harbor Health"])
    ]
    assert alerts.items[0].product_name == "LabSprint"


async def test_no_notice_without_asking(db_session, queue):
    user_id = await make_user(db_session, "quiet@example.com")
    goal, run = await _start(db_session, user_id)
    await _finish(db_session, user_id, run, "Larkspur")

    alerts = await search_controls.list_alerts(db_session, user_id=user_id, goal_id=goal.id)
    assert alerts.items == []


def test_the_routes_need_a_sign_in():
    base = f"/api/goals/{uuid4()}/founder"
    product = f"{base}/products/{uuid4()}"
    with TestClient(app) as client:
        assert client.get(f"{base}/search-alerts").status_code == 401
        assert client.get(f"{product}/search-settings").status_code == 401
        assert client.put(f"{product}/search-settings", json={}).status_code == 401
        assert client.post(f"{product}/customers/{uuid4()}/stop").status_code == 401
        liked = client.post(f"{product}/customers/like", json={"company": "Larkspur"})
        assert liked.status_code == 401


@pytest.mark.parametrize("answer", [202, 404])
async def test_a_stopped_running_search_is_cancelled_in_sourcing(
    db_session, queue, monkeypatch, answer
):
    """A sourcing too old to have the cancel call answers 404; the run still ends as stopped."""
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, f"stop-job-{answer}@example.com")
    goal, run = await _start(db_session, user_id)
    calls: list[tuple[str, str]] = []
    running = _search_body(str(run.id), "running")

    async def stop_on_second_read() -> None:
        await search_controls.stop_search(db_session, run_id=run.id, **ids(user_id, goal, run))

    async def sourcing(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/cancel"):
            body = running if answer == 202 else {"error": {"code": "not_found"}}
            return httpx.Response(answer, json=body)
        if [method for method, _ in calls].count("GET") == 2:
            await stop_on_second_read()
        return httpx.Response(202 if request.method == "POST" else 200, json=running)

    _use_sourcing(monkeypatch, sourcing)

    await job_module.find_customers_job({}, str(run.id), str(user_id), str(goal.id))

    assert calls[-1] == ("POST", f"/v1/customer-searches/{SEARCH_ID}/cancel")
    stored = await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=run.id)
    assert (stored.status, stored.error_code) == ("completed", "stopped")


async def test_the_limit_the_idle_pause_and_monday_twice_are_kept(db_session, queue):
    user_id = await make_user(db_session, "limits@example.com")
    goal, run = await _start(db_session, user_id)
    kwargs = ids(user_id, goal, run)

    async def save(**changes):
        return await search_controls.save_settings(
            db_session, body=SearchSettingsIn(**changes), now=NOW, **kwargs
        )

    before = await search_controls.get_settings(db_session, **kwargs)
    assert (before.daily_limit, before.pause_when_idle, before.monday_twice) == (None, True, False)
    await save(frequency="daily", daily_limit=10, pause_when_idle=False)
    # NOW is a Monday at 08:00, so the second look is the same day.
    twice = await save(monday_twice=True)
    assert (twice.hour, twice.next_run_at) == (8, NOW + timedelta(hours=6))
    kept = await search_controls.get_settings(db_session, **kwargs)
    assert (kept.daily_limit, kept.pause_when_idle, kept.monday_twice) == (10, False, True)
    assert (await save(daily_limit=None)).daily_limit is None
    with pytest.raises(ValueError):
        SearchSettingsIn(daily_limit=0)


@pytest.mark.parametrize(("pause", "started"), [(True, 0), (False, 1)])
async def test_a_week_away_pauses_unless_turned_off(db_session, queue, monkeypatch, pause, started):
    user_id = await make_user(db_session, f"week-{pause}@example.com")
    goal, run = await _start(db_session, user_id)
    await _finish(db_session, user_id, run)
    await search_controls.save_settings(
        db_session,
        body=SearchSettingsIn(frequency="daily", pause_when_idle=pause),
        now=NOW,
        **ids(user_id, goal, run),
    )
    later = NOW + timedelta(days=2)

    async def ten_days_ago(db, *, since):
        return {user_id} if since <= later - timedelta(days=10) else set()

    monkeypatch.setattr(users_db, "users_signed_in_since", ten_days_ago)

    assert await search_controls.run_due(db_session, now=later) == started


@pytest.mark.parametrize(("limit", "started", "room"), [(3, 1, 1), (2, 0, None), (None, 1, None)])
async def test_a_repeat_search_keeps_only_what_the_day_has_room_for(
    db_session, queue, monkeypatch, limit, started, room
):
    user_id = await make_user(db_session, f"room-{limit}@example.com")
    goal, first = await _start(db_session, user_id)
    await _finish(db_session, user_id, first, "Larkspur", "Harbor Health")
    kwargs = ids(user_id, goal, first)
    finished = (
        await pipeline_run_db.get_pipeline_run(db_session, user_id=user_id, run_id=first.id)
    ).finished_at
    # Two companies were already found on the day the search is due.
    due = finished.replace(hour=23, minute=59, second=59)
    await search_controls.save_settings(
        db_session,
        body=SearchSettingsIn(frequency="daily", daily_limit=limit),
        now=due - timedelta(days=1),
        **kwargs,
    )

    async def signed_in(db, *, since):
        return {user_id}

    monkeypatch.setattr(users_db, "users_signed_in_since", signed_in)

    assert await search_controls.run_due(db_session, now=due) == started
    run = await pipeline_run_db.find_active_run(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        kind=founder_runs.KIND,
        subject=first.subject,
    )
    assert (run is not None) == bool(started)
    if run is not None:
        assert run.params.get("limit") == room


async def test_a_limited_search_saves_only_the_best(db_session, queue, monkeypatch):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "best@example.com")
    goal = await _goal(db_session, user_id)
    product = await _first_product(db_session, user_id, goal)
    run = await service.start_run(
        db_session, user_id=user_id, goal_id=goal.id, product_id=product.id, limit=1
    )
    one = FOUND["customers"][0]
    found = [
        {**one, "name": "Second", "url": "https://second.example.com", "rank": 2},
        {**one, "name": "First", "url": "https://first.example.com", "rank": 1},
    ]
    done = _search_body(str(run.id), customers=found)

    async def sourcing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=done)

    _use_sourcing(monkeypatch, sourcing)

    await job_module.find_customers_job({}, str(run.id), str(user_id), str(goal.id))

    stored = await founder_results_db.get_founder_result(
        db_session, user_id=user_id, pipeline_run_id=run.id
    )
    assert [c["name"] for c in stored["customers"]] == ["First"]


async def test_with_billing_on_a_free_founder_gets_no_scheduled_search(
    db_session, queue, monkeypatch
):
    user_id = await make_user(db_session, "free-due@example.com")
    goal, run = await _start(db_session, user_id)
    await _finish(db_session, user_id, run, "Larkspur")
    await search_controls.save_settings(
        db_session,
        body=SearchSettingsIn(frequency="daily"),
        now=NOW,
        **ids(user_id, goal, run),
    )

    async def signed_in(db, *, since):
        return {user_id}

    monkeypatch.setattr(users_db, "users_signed_in_since", signed_in)
    monkeypatch.setattr(settings, "billing_enabled", True)
    assert await search_controls.run_due(db_session, now=NOW + timedelta(days=1)) == 0

    await give_credits(db_session, user_id)
    assert await search_controls.run_due(db_session, now=NOW + timedelta(days=2)) == 1
