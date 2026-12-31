"""A founder sees customers while the search still runs: the job keeps what
sourcing has found so far, the run reads back with it first, and the saved
result (or a failure) replaces it."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import pytest

from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.journeys.founder import outreach as founder_outreach
from app.models.person import Person
from app.pipelines.founder_customers.jobs import find_customers as job_module
from app.pipelines.founder_customers.schemas.founder import Customer, FounderResultBody
from app.pipelines.founder_customers.schemas.sourcing import SourcingCustomerSearch
from app.pipelines.founder_customers.services import (
    founder_runs,
    founder_search,
    live_customers,
    write_ahead,
)
from app.pipelines.founder_customers.services.outreach_contacts import customer_key
from tests.career_arc_builders import FakeRedis
from tests.founder_customers.test_outreach import CUSTOMER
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


async def test_an_empty_read_after_shown_rows_clears_them(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
):
    seen: list[list[str]] = []

    async def remember(customers) -> None:
        seen.append([c.name for c in customers])

    user_id = await make_user(db_session, "live-empty@example.com")
    _goal, run = await _start(db_session, user_id)
    fake = FakeSourcing(
        _search_body(str(run.id), "running"),  # the read before waiting
        _search_body(str(run.id), "running"),
        _search_body(str(run.id), "running", customers=[FIRST]),
        _search_body(str(run.id), "running"),
        _search_body(str(run.id), "running"),
        _search_body(str(run.id), "completed", **FOUND),
    )
    _use_sourcing(monkeypatch, fake)
    client = founder_search.open_client()
    first = await client.get_customer_search(UUID(SEARCH_ID))

    await founder_search.wait_for_search(client, first, on_customers=remember)

    assert seen == [["Docker Lahore"], []]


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


async def _write(db_session, user_id, goal, run, **chosen):
    """What the Write button sends: the run the page named and the customer."""
    return await founder_outreach.start_contact(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        product_id=UUID(run.subject),
        run_id=run.id,
        **chosen,
    )


async def _repeat_search(db_session, monkeypatch, email):
    """A finished search that found Docker Lahore, and a second one running
    that has found Kubernetes Karachi so far. Reading the second puts Kubernetes
    Karachi first, so the numbers moved; the page shows that list under the
    first search's id."""
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, email)
    await _make_profile(db_session, user_id)
    goal, first = await _start(db_session, user_id)
    _use_sourcing(monkeypatch, FakeSourcing(_search_body(str(first.id), **FOUND)))
    await job_module.find_customers_job({}, str(first.id), str(user_id), str(goal.id))
    second = await _search(db_session, user_id, goal, UUID(first.subject))
    # One test transaction gives both runs the same start time; keep them in order.
    first.created_at = second.created_at - timedelta(minutes=5)
    await db_session.commit()
    await pipeline_run_db.claim_run(db_session, run_id=second.id)
    await _keep(second.id, [SECOND])
    return user_id, goal, first, second


async def test_writing_to_a_new_company_on_a_repeat_search_picks_that_company(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
    redis,
):
    user_id, goal, first, _second = await _repeat_search(db_session, monkeypatch, "rep@x.test")
    shown = Customer.model_validate(SECOND)

    out = await _write(
        db_session,
        user_id,
        goal,
        first,
        rank=1,
        name="Kubernetes Karachi",
        company_key=customer_key(shown),
    )

    assert out.customer.name == "Kubernetes Karachi"


async def test_a_rank_alone_is_refused_while_the_numbers_move(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
    redis,
):
    user_id, goal, first, second = await _repeat_search(db_session, monkeypatch, "rk@x.test")

    # Number 1 on the page is Kubernetes Karachi, but number 1 of the first
    # search is Docker Lahore: never write to Docker Lahore for it.
    for run in (first, second):
        with pytest.raises(AppError) as caught:
            await _write(db_session, user_id, goal, run, rank=1)
        assert caught.value.code == "founder_customer_list_changed"


async def test_a_rank_alone_still_works_when_nothing_moves(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "rank-still@x.test")
    await _make_profile(db_session, user_id)
    goal, run = await _start(db_session, user_id)
    _use_sourcing(monkeypatch, FakeSourcing(_search_body(str(run.id), **FOUND)))
    await job_module.find_customers_job({}, str(run.id), str(user_id), str(goal.id))

    out = await _write(db_session, user_id, goal, run, rank=1)

    assert out.customer.name == "Docker Lahore"


async def test_two_companies_with_one_name_are_told_apart_by_their_key(
    db_session,
    queue,  # noqa: F811
    redis,
):
    user_id = await make_user(db_session, "same-name@x.test")
    await _make_profile(db_session, user_id)
    goal, run = await _start(db_session, user_id)
    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    twin = {**FIRST, "url": "https://meetup.com/docker-lahore-2"}
    await _keep(run.id, [{**twin, "rank": 1}, {**FIRST, "rank": 2}])
    wanted = Customer.model_validate(FIRST)

    out = await _write(
        db_session,
        user_id,
        goal,
        run,
        rank=1,
        name="Docker Lahore",
        company_key=customer_key(wanted),
    )
    assert out.customer.url == FIRST["url"]

    # A name shared by two, while the list moves: neither is guessed.
    with pytest.raises(AppError) as caught:
        await _write(db_session, user_id, goal, run, rank=2, name="Docker Lahore")
    assert caught.value.code == "founder_customer_not_found"


async def test_a_contact_started_while_the_search_ran_gets_the_buyer_when_saved(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
    redis,
):
    monkeypatch.setattr(write_ahead, "get_arq_pool", lambda: FakeRedis())
    user_id = await make_user(db_session, "live-refresh@x.test")
    await _make_profile(db_session, user_id)
    goal, run = await _start(db_session, user_id)
    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    partial = Customer.model_validate({**CUSTOMER, "contact": {"route": "email"}})
    await live_customers.save(run.id, [partial])
    out = await _write(db_session, user_id, goal, run, rank=1, company_key=customer_key(partial))
    person = await db_session.get(Person, out.person_id)
    assert person.name == "Acme Cloud" and person.email is None

    await founder_runs.save_result(
        db_session,
        user_id=user_id,
        run_id=run.id,
        result=FounderResultBody(customers=[Customer.model_validate(CUSTOMER)]),
    )

    await db_session.refresh(person)
    assert person.name == "Maya Rao"
    assert person.email == "maya@acmecloud.io"


# What sourcing sends for a company it found but has not researched yet.
EARLY = {
    "kind": "company",
    "name": "Early Labs",
    "url": "https://earlylabs.dev",
    "found_by": ["web_search"],
    "checking": True,
}


async def test_a_company_still_being_checked_reads_back_marked_and_numbered_last(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
    redis,
):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "live-checking@example.com")
    goal, first = await _start(db_session, user_id)
    _use_sourcing(monkeypatch, FakeSourcing(_search_body(str(first.id), **FOUND)))
    await job_module.find_customers_job({}, str(first.id), str(user_id), str(goal.id))
    second = await _search(db_session, user_id, goal, UUID(first.subject))
    await pipeline_run_db.claim_run(db_session, run_id=second.id)
    # The second early row is one an earlier search already decided.
    await _keep(second.id, [EARLY, {**FIRST, "checking": True, "why": "", "proof": []}])

    result = await _read(db_session, user_id, goal, second)

    assert [(c.name, c.rank, c.checking) for c in result.customers] == [
        ("Docker Lahore", 1, False),
        ("Early Labs", 2, True),
    ]
    assert result.customers[0].why == FIRST["why"]


async def test_nobody_can_write_to_a_company_still_being_checked(
    db_session,
    queue,  # noqa: F811
    redis,
):
    user_id = await make_user(db_session, "live-checking-write@example.com")
    await _make_profile(db_session, user_id)
    goal, run = await _start(db_session, user_id)
    await pipeline_run_db.claim_run(db_session, run_id=run.id)
    await _keep(run.id, [EARLY])

    with pytest.raises(AppError) as caught:
        await _write(db_session, user_id, goal, run, rank=1, name="Early Labs")

    assert caught.value.code == "founder_customer_checking"


async def test_a_company_still_being_checked_is_never_saved(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
    redis,
):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "live-checking-final@example.com")
    goal, run = await _start(db_session, user_id)
    body = _search_body(str(run.id), **{**FOUND, "customers": [FIRST, EARLY]})
    _use_sourcing(monkeypatch, FakeSourcing(body))
    await job_module.find_customers_job({}, str(run.id), str(user_id), str(goal.id))

    result = await _read(db_session, user_id, goal, run)

    assert [c.name for c in result.customers] == ["Docker Lahore"]


def test_the_funding_and_tags_sourcing_read_reach_the_founder():
    funding = {
        "stage": "Series A",
        "amount_usd": 12_000_000,
        "reported_on": "2026-09-14",
        "url": "https://news.example/acme",
    }
    body = _search_body(
        "r1", "completed", customers=[{**FIRST, "funding": funding, "tags": ["SaaS"]}, SECOND]
    )

    first, second = founder_search.customers_of(SourcingCustomerSearch.model_validate(body))

    assert first.model_dump(mode="json")["funding"] == funding
    assert first.tags == ["SaaS"]
    assert second.funding is None and second.tags == []
