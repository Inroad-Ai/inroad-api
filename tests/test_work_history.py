"""GET /api/goals/{id}/work/history: what a goal's searches did over a period."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.db import pipeline_step as step_db
from app.db.session import get_db
from app.main import app
from app.models.company import Company
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.pipelines.founder_customers.models.founder_result import FounderResult
from app.pipelines.meet_people.models.meet_people import MeetPeopleResult
from app.services import work_history
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio
NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)
GARDENERS = {"intent": {"who": "Soil gardeners", "where": ["Leeds", "York"]}}


async def _run(db, user, goal, kind="meet_people_find", status="completed", ago=None, **more):
    ended = NOW - (ago or timedelta())
    run = PipelineRun(
        user_id=user,
        goal_id=goal,
        kind=kind,
        status=status,
        started_at=ended - timedelta(seconds=more.pop("took", 60)),
        finished_at=None if status in ("pending", "running") else ended,
        **more,
    )
    db.add(run)
    await db.flush()
    return run


async def _person(db, user, goal, run, name, score):
    person = Person(
        user_id=user,
        goal_id=goal,
        run_id=run.id,
        name=name,
        role_category="other",
        dedup_key=name.lower(),
        rank_score=score,
    )
    db.add(person)
    await db.flush()
    return person


async def _read(db, user, goal, **more):
    return await work_history.read(
        db, user_id=user, goal_id=goal, **{"days": 7, "now": NOW, **more}
    )


async def test_each_run_says_what_it_looked_for_and_who_it_found(db_session):
    user = await make_user(db_session, "history@example.com")
    goal = await goal_id_for(db_session, user, "meet_people")
    run = await _run(db_session, user, goal, params=GARDENERS)
    await _person(db_session, user, goal, run, "Bo Lind", 40)
    best = await _person(db_session, user, goal, run, "Ana Ruiz", 90)

    out = await _read(db_session, user, goal)

    item = out.items[0]
    assert (item.kind, item.looked_for, item.found) == (
        "people_search",
        "Soil gardeners · Leeds, York",
        2,
    )
    assert [f.name for f in item.first_found] == ["Ana Ruiz", "Bo Lind"]
    assert item.first_found[0].person_id == best.id


async def test_a_search_keeps_its_number_when_a_later_one_finds_them_again(db_session):
    user = await make_user(db_session, "history-again@example.com")
    goal = await goal_id_for(db_session, user, "meet_people")
    first = await _run(db_session, user, goal, ago=timedelta(days=2))
    second = await _run(db_session, user, goal)
    # Ten were found first. Eight of them turned up again, so they hang on the second run.
    for i in range(10):
        await _person(db_session, user, goal, first if i < 2 else second, f"Person {i}", 50)
    for run, kept in ((first, 10), (second, 8)):
        db_session.add(
            MeetPeopleResult(
                user_id=user, goal_id=goal, run_id=run.id, counts={"kept": kept}, notes=[]
            )
        )
    await db_session.flush()

    out = await _read(db_session, user, goal)

    assert [(item.id, item.found) for item in out.items] == [
        (str(second.id), 8),
        (str(first.id), 10),
    ]
    assert out.stats.kinds[0].found == 18


async def test_customers_and_saved_companies_are_named(db_session):
    user = await make_user(db_session, "names@example.com")
    goal = await goal_id_for(db_session, user)
    company = Company(
        user_id=user, goal_id=goal, domain="stripe.com", matched_role_title="Backend Engineer"
    )
    db_session.add(company)
    search = await _run(db_session, user, goal, "founder_customers", params={"profile": {}})
    db_session.add(
        FounderResult(
            user_id=user,
            pipeline_run_id=search.id,
            result={"customers": [{"name": "Acme"}, {"name": None}]},
        )
    )
    jobs = await _run(db_session, user, goal, "company_match", ago=timedelta(hours=1))
    step = await step_db.start_step(db_session, pipeline_run_id=jobs.id, step_name="save_matches")
    await step_db.finish_step(
        db_session,
        step_id=step.id,
        status="succeeded",
        output={"saved_company_ids": [str(company.id), str(uuid4())]},
    )

    out = await _read(db_session, user, goal)

    assert [(i.kind, [f.name for f in i.first_found], i.found) for i in out.items] == [
        ("customer_search", ["Acme"], 2),
        ("job_search", ["Stripe"], 2),
    ]
    assert out.items[1].first_found[0].company_id == company.id


async def test_a_search_for_one_thing_counts_that_and_nobody_unread(db_session):
    user = await make_user(db_session, "one-thing@example.com")
    goal = await goal_id_for(db_session, user)
    result = {
        "customers": [{"name": "Acme"}, {"name": "Globex", "checked": False}],
        "competitors": [{"name": "Killercoda"}, {"name": "KodeKloud"}],
        "investors": [{"name": "Northfield"}],
    }
    for task, hours in ((None, 1), ("check", 2), ("competitors", 3), ("investors", 4)):
        params = {"profile": {}, **({"ask": {"task": task}} if task else {})}
        run = await _run(
            db_session, user, goal, "founder_customers", ago=timedelta(hours=hours), params=params
        )
        db_session.add(FounderResult(user_id=user, pipeline_run_id=run.id, result=result))
    await db_session.flush()

    out = await _read(db_session, user, goal)

    assert [(i.task, i.found, [f.name for f in i.first_found]) for i in out.items] == [
        (None, 1, ["Acme"]),
        ("check", 1, ["Acme"]),
        ("competitors", 2, ["Killercoda", "KodeKloud"]),
        ("investors", 1, ["Northfield"]),
    ]
    assert out.stats.kinds[0].found == 2


async def test_search_and_filters_narrow_the_list_and_not_the_totals(db_session):
    user = await make_user(db_session, "filters@example.com")
    goal = await goal_id_for(db_session, user, "meet_people")
    found = await _run(db_session, user, goal, params=GARDENERS)
    await _person(db_session, user, goal, found, "Ana Ruiz", 90)
    await _run(db_session, user, goal, status="failed", error="Stopped.", ago=timedelta(days=1))
    await _run(db_session, user, goal, "outreach_draft", ago=timedelta(days=2))

    async def ids(**more):
        out = await _read(db_session, user, goal, **more)
        assert (out.stats.completed, out.stats.failed) == (2, 1)
        return out.total, [i.kind for i in out.items]

    assert await ids(q="ruiz leeds") == (1, ["people_search"])
    assert await ids(q="nobody") == (0, [])
    assert await ids(status="failed") == (1, ["people_search"])
    assert await ids(kind="draft") == (1, ["draft"])
    assert await ids(to_day=date(2026, 12, 26)) == (1, ["draft"])
    assert await ids(from_day=date(2026, 12, 27), to_day=date(2026, 12, 27)) == (
        1,
        ["people_search"],
    )
    assert await ids(limit=1, offset=1) == (3, ["people_search"])


async def test_totals_by_day_kind_and_time(db_session):
    user = await make_user(db_session, "totals@example.com")
    goal = await goal_id_for(db_session, user, "meet_people")
    first = await _run(db_session, user, goal, took=60)
    await _person(db_session, user, goal, first, "Ana Ruiz", 90)
    await _run(db_session, user, goal, took=180, ago=timedelta(days=1))
    await _run(db_session, user, goal, "outreach_draft", took=5)
    await _run(db_session, user, goal, status="failed", ago=timedelta(days=1))
    await _run(db_session, user, goal, status="running")
    await _run(db_session, user, goal, ago=timedelta(days=7))

    stats = (await _read(db_session, user, goal)).stats

    assert (len(stats.days), stats.days[0].day) == (7, date(2026, 12, 22))
    assert [(d.completed, d.failed, d.found) for d in stats.days[-2:]] == [(1, 1, 0), (2, 0, 1)]
    assert [(k.kind, k.runs, k.found) for k in stats.kinds] == [
        ("people_search", 3, 1),
        ("draft", 1, 0),
    ]
    assert stats.typical_seconds == 120


async def test_a_day_is_the_callers_own(db_session):
    user = await make_user(db_session, "zone@example.com")
    goal = await goal_id_for(db_session, user, "meet_people")
    # 20:00 UTC on the 27th is 01:00 on the 28th, five hours ahead.
    await _run(db_session, user, goal, ago=timedelta(hours=16))

    here = (await _read(db_session, user, goal, days=1, utc_offset=300)).stats
    utc = (await _read(db_session, user, goal, days=1)).stats

    assert (here.days[0].day, here.days[0].completed) == (date(2026, 12, 28), 1)
    assert utc.completed == 0


async def test_a_quiet_goal_and_someone_elses(db_session):
    user = await make_user(db_session, "quiet@example.com")
    goal = await goal_id_for(db_session, user)

    out = await _read(db_session, user, goal)
    assert (out.items, out.total, out.stats.typical_seconds) == ([], 0, None)
    with pytest.raises(AppError):
        await _read(db_session, uuid4(), goal)


async def test_the_route_reads_its_filters(db_session):
    user = await make_user(db_session, "route@example.com")
    goal = await goal_id_for(db_session, user, "meet_people")
    ended = datetime.now(UTC) - timedelta(minutes=5)
    await _run(db_session, user, goal, params=GARDENERS, ago=NOW - ended)

    async def session():
        yield db_session

    app.dependency_overrides[get_db] = session
    app.dependency_overrides[require_user_id] = lambda: user
    path = f"/api/goals/{goal}/work/history"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            found = await client.get(f"{path}?q=soil&kind=people_search&outcome=completed")
            assert (found.status_code, found.json()["total"]) == (200, 1)
            assert (await client.get(f"{path}?outcome=failed")).json()["total"] == 0
            assert (await client.get(f"{path}?days=91")).status_code == 422
            assert (await client.get(f"{path}?outcome=running")).status_code == 422
    finally:
        app.dependency_overrides.clear()
