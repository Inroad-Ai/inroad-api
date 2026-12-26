"""A founder sees customers while the search still runs: the job keeps what
sourcing has found so far, the run reads back with it first, and the saved
result (or a failure) replaces it."""

from __future__ import annotations

from uuid import UUID

import pytest

from app.db import pipeline_run as pipeline_run_db
from app.journeys.founder import outreach as founder_outreach
from app.pipelines.founder_customers.jobs import find_customers as job_module
from app.pipelines.founder_customers.schemas.sourcing import SourcingCustomerSearch
from app.pipelines.founder_customers.services import founder_search, live_customers
from tests.founder_customers.test_progress import _Redis
from tests.founder_customers.test_runs import (
    FOUND,
    SEARCH_ID,
    FakeSourcing,
    _patch_session_factory,
    _read,
    _search,
    _search_body,
    _start,
    _use_sourcing,
    queue,  # noqa: F401
)
from tests.helpers import make_user
from tests.test_outreach import _make_profile

FIRST = FOUND["customers"][0]
SECOND = {**FIRST, "name": "Kubernetes Karachi", "url": "https://meetup.com/k8s-karachi"}


async def _keep(run_id: UUID, customers: list[dict]) -> None:
    """What the job keeps after a running read that found `customers`."""
    body = _search_body(str(run_id), "running", customers=customers)
    search = SourcingCustomerSearch.model_validate(body)
    await live_customers.save(run_id, founder_search.customers_of(search))


@pytest.fixture
def redis(monkeypatch) -> _Redis:
    fake = _Redis()
    monkeypatch.setattr(live_customers, "get_arq_pool", lambda: fake)
    return fake


async def test_each_running_read_passes_on_the_customers_so_far(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
):
    seen: list[list[str]] = []

    async def remember(customers) -> None:
        seen.append([c.name for c in customers])

    user_id = await make_user(db_session, "live-poll@example.com")
    _goal, run = await _start(db_session, user_id)
    fake = FakeSourcing(
        _search_body(str(run.id), "running"),  # the read before waiting
        _search_body(str(run.id), "running"),
        _search_body(str(run.id), "running", customers=[FIRST]),
        _search_body(str(run.id), "running", customers=[{**SECOND, "rank": 1}, FIRST]),
        _search_body(str(run.id), "completed", **FOUND),
    )
    _use_sourcing(monkeypatch, fake)
    client = founder_search.open_client()
    first = await client.get_customer_search(UUID(SEARCH_ID))

    final = await founder_search.wait_for_search(client, first, on_customers=remember)

    assert seen == [["Docker Lahore"], ["Kubernetes Karachi", "Docker Lahore"]]
    assert [c.name for c in final.customers] == ["Docker Lahore"]


async def test_a_running_search_reads_back_with_the_customers_so_far_first(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
    redis,
):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "live-read@example.com")
    goal, first = await _start(db_session, user_id)
    _use_sourcing(monkeypatch, FakeSourcing(_search_body(str(first.id), **FOUND)))
    await job_module.find_customers_job({}, str(first.id), str(user_id), str(goal.id))
    second = await _search(db_session, user_id, goal, UUID(first.subject))
    await pipeline_run_db.claim_run(db_session, run_id=second.id)
    await _keep(second.id, [SECOND])

    result = await _read(db_session, user_id, goal, second)

    assert result.status == "running"
    assert [(c.name, c.rank, c.found_in) for c in result.customers] == [
        ("Kubernetes Karachi", 1, [second.id]),
        ("Docker Lahore", 2, [first.id]),
    ]
    # Only finished searches are listed as searches.
    assert [s.run_id for s in result.searches] == [first.id]


async def test_the_saved_result_replaces_the_customers_so_far(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
    redis,
):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "live-final@example.com")
    goal, run = await _start(db_session, user_id)
    await _keep(run.id, [SECOND])
    _use_sourcing(monkeypatch, FakeSourcing(_search_body(str(run.id), **FOUND)))
    await job_module.find_customers_job({}, str(run.id), str(user_id), str(goal.id))

    result = await _read(db_session, user_id, goal, run)
    assert result.status == "completed"
    assert [c.name for c in result.customers] == ["Docker Lahore"]


async def test_a_failed_search_never_shows_the_customers_so_far(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
    redis,
):
    user_id = await make_user(db_session, "live-failed@example.com")
    goal, run = await _start(db_session, user_id)
    await _keep(run.id, [SECOND])
    await pipeline_run_db.mark_finished(db_session, run_id=run.id, status="failed")

    result = await _read(db_session, user_id, goal, run)

    assert result.status == "failed" and result.customers == []


async def test_a_customer_is_chosen_by_name_when_the_list_was_renumbered(
    db_session,
    queue,  # noqa: F811
    redis,
):
    user_id = await make_user(db_session, "live-write@example.com")
    await _make_profile(db_session, user_id)
    goal, run = await _start(db_session, user_id)
    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    renumbered = [{**SECOND, "rank": 1}, {**FIRST, "rank": 2}]
    await _keep(run.id, renumbered)

    # The page read Docker Lahore as number 1 before the list changed.
    out = await founder_outreach.start_contact(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        product_id=UUID(run.subject),
        run_id=run.id,
        rank=1,
        name="docker lahore",
    )

    assert out.customer.name == "Docker Lahore"
