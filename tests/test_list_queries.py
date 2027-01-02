"""How many reads the lists take, that their totals stay right without always counting,
and that the overview counts in the database what it used to count row by row."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from app.db import companies as companies_db
from app.db import people as people_db
from app.db.paging import total_from_page
from app.models.company import Company
from app.models.person import Person
from app.pipelines.meet_people.db import meetings as meetings_db
from app.schemas.company import CompanySort
from app.services import companies as companies_service
from app.services import overview_insights
from app.services import today as today_service
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user


@contextmanager
def statements() -> Iterator[list[str]]:
    """What is sent to the database while this is open."""
    sent: list[str] = []

    def note(_conn, _cursor, statement, *_rest):
        sent.append(statement)

    event.listen(Engine, "before_cursor_execute", note)
    try:
        yield sent
    finally:
        event.remove(Engine, "before_cursor_execute", note)


def counts(sent: list[str]) -> int:
    return sum("count(*)" in s for s in sent)


async def owner_with(db, email: str, companies: int, **fields):
    user = await make_user(db, email)
    rows = [
        Company(user_id=user, domain=f"c{i:02}.example.com", **fields) for i in range(companies)
    ]
    db.add_all(rows)
    await db.flush()
    return user, await goal_id_for(db, user), rows


@pytest.mark.parametrize(
    ("rows", "offset", "limit", "total"),
    [
        (3, 0, 10, 3),
        (0, 0, 10, 0),
        (4, 20, 10, 24),
        (10, 0, 10, None),  # full: there may be more
        (0, 30, 10, None),  # past the end: only a count can tell
    ],
)
def test_a_page_that_shows_the_total_needs_no_count(rows, offset, limit, total):
    assert total_from_page([1] * rows, offset=offset, limit=limit) == total


@pytest.mark.parametrize(("page", "shown", "reads"), [(1, 2, 2), (2, 2, 2), (3, 1, 1), (4, 0, 2)])
async def test_every_page_of_companies_reports_the_same_total(db_session, page, shown, reads):
    user, goal, _ = await owner_with(db_session, "pages@lists.test", 5)

    with statements() as sent:
        rows, total = await companies_db.list_companies(
            db_session,
            user_id=user,
            goal_id=goal,
            search=None,
            stage=None,
            sort=CompanySort.domain_asc,
            page=page,
            page_size=2,
        )

    assert (len(rows), total, len(sent)) == (shown, 5, reads)


@pytest.mark.parametrize(("page", "shown", "reads"), [(1, 2, 2), (2, 1, 1), (3, 0, 2)])
async def test_every_page_of_people_reports_the_same_total(db_session, page, shown, reads):
    user, goal, companies = await owner_with(db_session, "people@lists.test", 1)
    db_session.add_all(
        Person(
            user_id=user,
            company_id=companies[0].id,
            name=f"Person {i}",
            role_category="founder",
            dedup_key=str(i),
        )
        for i in range(3)
    )
    await db_session.flush()

    with statements() as sent:
        rows, total = await people_db.list_people(
            db_session, user_id=user, goal_id=goal, stage=None, page=page, page_size=2
        )

    assert (len(rows), total, len(sent)) == (shown, 3, reads)


async def test_today_and_the_insights_never_count_what_they_do_not_show(db_session):
    user, goal, _ = await owner_with(db_session, "today@lists.test", 40, stage="contacted")

    with statements() as sent:
        await today_service.queue(db_session, user_id=user, goal_id=goal)
        await overview_insights.overview(db_session, user_id=user, goal_id=goal)

    assert counts(sent) == 0


async def test_today_takes_no_more_reads_for_more_companies(db_session):
    few, few_goal, _ = await owner_with(db_session, "few@lists.test", 1, stage="responded")
    many, many_goal, _ = await owner_with(db_session, "many@lists.test", 20, stage="responded")

    with statements() as one:
        await today_service.queue(db_session, user_id=few, goal_id=few_goal)
    with statements() as twenty:
        await today_service.queue(db_session, user_id=many, goal_id=many_goal)

    assert len(twenty) == len(one)


async def test_the_overview_is_one_read_and_weeks_turn_over_on_monday_utc(db_session):
    now = datetime.now(UTC)
    monday = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    user, goal, rows = await owner_with(db_session, "weeks@lists.test", 5)
    oldest = monday - timedelta(weeks=companies_service.WEEKLY_TREND_WEEKS - 1)
    for row, saved in zip(
        rows,
        [
            monday,
            monday - timedelta(seconds=1),
            oldest,
            oldest - timedelta(seconds=1),  # before the chart starts: in the total only
            now + timedelta(days=14),  # a clock that ran ahead
        ],
        strict=True,
    ):
        row.created_at = saved
    await db_session.flush()

    with statements() as sent:
        stats = await companies_service.get_overview_stats(
            db_session, user_id=user, goal_id=goal, contacted_window_days=14
        )

    weeks = {point.week_start: point.count for point in stats.companies_by_week}
    assert len(sent) == 1
    assert stats.total_companies == stats.by_stage["researched"] == 5
    assert weeks[monday.date()] == 1
    assert weeks[monday.date() - timedelta(weeks=1)] == 1
    assert weeks[oldest.date()] == 1
    assert sum(weeks.values()) == 3


async def test_an_empty_overview_is_all_zeros(db_session):
    user, goal, _ = await owner_with(db_session, "empty@lists.test", 0)

    stats = await companies_service.get_overview_stats(
        db_session, user_id=user, goal_id=goal, contacted_window_days=14
    )

    assert stats.total_companies == 0
    assert set(stats.by_stage.values()) == {0}


async def test_more_people_than_one_statement_takes_values_for(db_session):
    user = await make_user(db_session, "crowd@lists.test")

    ids = [uuid4() for _ in range(40_000)]
    assert await meetings_db.first_sends(db_session, user_id=user, person_ids=ids) == {}


@pytest.mark.parametrize(
    ("sort", "stage", "index"),
    [
        (CompanySort.updated_desc, None, "companies_user_goal_updated_idx"),
        (CompanySort.updated_asc, "contacted", "companies_user_goal_stage_updated_idx"),
        (CompanySort.fit_desc, None, "companies_user_goal_fit_idx"),
    ],
)
async def test_the_lists_are_written_the_way_their_index_is(db_session, sort, stage, index):
    """An index on an expression is only used by a query that spells it the same way."""
    user, goal, _ = await owner_with(db_session, "plans@lists.test", 3)
    with statements() as sent:
        await companies_db.first_companies(
            db_session, user_id=user, goal_id=goal, stage=stage, sort=sort, limit=2
        )
    await db_session.execute(text("set local enable_seqscan = off"))
    await db_session.execute(text("set local enable_bitmapscan = off"))
    await db_session.execute(text("set local enable_sort = off"))
    await db_session.execute(text("set local enable_incremental_sort = off"))
    order = sent[0].split("ORDER BY")[1].split("LIMIT")[0]
    where = f"user_id = '{user}' and goal_id = '{goal}'"
    where += f" and stage = '{stage}'" if stage else ""
    plan = await db_session.scalars(
        text(f"explain select * from companies where {where} order by {order}")
    )
    assert index in "\n".join(plan)
