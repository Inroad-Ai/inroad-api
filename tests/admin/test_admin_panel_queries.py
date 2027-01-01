"""Goal diagnostics and the run list: what they answer and how much they read."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import event, update

from app.admin_panel import runs, users
from app.models.company import Company
from app.models.goal import Goal
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.pipelines.founder_customers.models.founder_product import FounderProduct
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner

START = datetime(2026, 1, 1, tzinfo=UTC)


async def _goal(db, journey: str = "job_seeker"):
    user_id = await _owner(db, f"{uuid4().hex[:8]}@example.com")
    goal_id = await goal_id_for(db, user_id)
    await db.execute(update(Goal).where(Goal.id == goal_id).values(journey=journey))
    return user_id, goal_id


async def _records(db, user_id, goal_id) -> None:
    for domain, stage in (("a.com", "researched"), ("b.com", "researched"), ("c.com", "closed")):
        db.add(Company(user_id=user_id, goal_id=goal_id, domain=domain, stage=stage))
    db.add(
        Person(
            user_id=user_id,
            goal_id=goal_id,
            name="Dana",
            role_category="founder",
            dedup_key="dana",
            email="dana@a.com",
        )
    )
    await db.flush()


def _states(found) -> dict[str, tuple[str, str | None]]:
    return {step.key: (step.state, step.detail) for step in found.journey_trace}


@pytest.mark.parametrize("products", [0, 1])
async def test_founder_diagnostics(db_session, products):
    user_id, goal_id = await _goal(db_session, "founder")
    await _records(db_session, user_id, goal_id)
    if products:
        db_session.add(FounderProduct(user_id=user_id, goal_id=goal_id))
        await db_session.flush()

    found = await users.diagnostics(db_session, user_id, goal_id)

    assert found.readiness == ("ready" if products else "missing founder brief")
    assert found.missing_inputs == ([] if products else ["founder_product"])
    assert {row.stage: row.count for row in found.company_stages} == {"researched": 2, "closed": 1}
    assert {row.stage: row.count for row in found.people_stages} == {"found": 1}
    assert found.exclusions == []
    states = _states(found)
    assert states["product"][1] == f"{products} product(s); last change shown as version time"
    assert states["people"] == ("done", "1")
    assert states["addresses"] == ("done", "1")
    assert states["drafts"] == ("empty", "0")


async def test_job_seeker_diagnostics(db_session):
    user_id, goal_id = await _goal(db_session)
    await _records(db_session, user_id, goal_id)

    found = await users.diagnostics(db_session, user_id, goal_id)

    assert found.readiness.endswith("/100)")
    assert {row.stage: row.count for row in found.company_stages} == {"researched": 2, "closed": 1}
    assert {row.stage: row.count for row in found.people_stages} == {"found": 1}
    assert found.exclusions == []
    states = _states(found)
    assert states["companies"] == ("done", "3")
    assert states["researched"] == ("empty", "0")
    assert states["people"] == ("done", "1")


async def _run(db, user_id, goal_id, minute: int, outputs, status: str = "completed"):
    run = PipelineRun(
        user_id=user_id,
        goal_id=goal_id,
        kind="company_match",
        status=status,
        created_at=START + timedelta(minutes=minute),
    )
    db.add(run)
    await db.flush()
    # Added newest first, so the order has to come from started_at.
    for index, output in reversed(list(enumerate(outputs))):
        db.add(
            PipelineStep(
                pipeline_run_id=run.id,
                step_name="find",
                status="succeeded",
                output=output,
                started_at=START + timedelta(seconds=index),
            )
        )
    await db.flush()
    return run.id


async def _page(db, user_id, limit: int = 50, cursor: str | None = None):
    """The run list, with the statements it sent that read steps."""
    seen: list[str] = []

    def record(conn, cursor_, statement, *args) -> None:
        if "pipeline_steps" in statement:
            seen.append(statement)

    connection = (await db.connection()).sync_connection
    event.listen(connection, "before_cursor_execute", record)
    try:
        found = await runs.page(
            db,
            user_id=user_id,
            goal_id=None,
            kind=None,
            status=None,
            error_code=None,
            days=None,
            cursor=cursor,
            limit=limit,
        )
    finally:
        event.remove(connection, "before_cursor_execute", record)
    return found, seen


async def test_the_run_list_reads_all_steps_in_one_query(db_session):
    user_id, goal_id = await _goal(db_session)
    none, some = {"companies": []}, {"companies": ["a"]}
    expected = {
        await _run(db_session, user_id, goal_id, 1, [some, none]): "no_results",
        await _run(db_session, user_id, goal_id, 2, [none, some]): "succeeded",
        await _run(db_session, user_id, goal_id, 3, []): "succeeded",
        await _run(db_session, user_id, goal_id, 4, [none], status="failed"): "failed",
        # Only the first 200 steps are read, so the 200th decides.
        await _run(db_session, user_id, goal_id, 5, [some] * 199 + [none] + [some] * 5): (
            "no_results"
        ),
        await _run(db_session, user_id, goal_id, 6, [none] * 199 + [some] + [none] * 5): (
            "succeeded"
        ),
    }

    found, queries = await _page(db_session, user_id)

    assert [item.id for item in found.items] == list(reversed(expected))
    assert {item.id: item.outcome for item in found.items} == expected
    assert found.next_cursor is None
    assert len(queries) == 1

    first, queries = await _page(db_session, user_id, limit=4)
    rest, _ = await _page(db_session, user_id, limit=4, cursor=first.next_cursor)
    assert [item.id for item in first.items + rest.items] == list(reversed(expected))
    assert len(queries) == 1


async def test_the_run_list_reads_no_steps_without_a_completed_run(db_session):
    user_id, goal_id = await _goal(db_session)
    await _run(db_session, user_id, goal_id, 1, [{"companies": []}], status="failed")

    found, queries = await _page(db_session, user_id)

    assert [item.outcome for item in found.items] == ["failed"]
    assert queries == []
