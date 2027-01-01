"""Searches for one thing (more competitors, more investors, a check of the
companies nobody checked), what they are sent, and how the lists read after."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.errors import AppError
from app.journeys.founder import reporting, search_controls
from app.journeys.founder import service as founder_service
from app.main import app
from app.pipelines.founder_customers.db import founder_results as results_db
from app.pipelines.founder_customers.jobs import find_customers as job_module
from app.pipelines.founder_customers.schemas.founder import (
    Competitor,
    Customer,
    FounderResultBody,
    Investor,
)
from app.pipelines.founder_customers.services import (
    founder_runs,
    search_ask,
    search_history,
    write_ahead,
)
from app.pipelines.founder_customers.services.search_history import FinishedSearch, combine
from tests.founder_customers.test_runs import (
    FakeSourcing,
    _patch_session_factory,
    _read,
    _search,
    _search_body,
    _start,
    _use_sourcing,
    queue,  # noqa: F401 - fixture
)
from tests.helpers import make_user

NOW = datetime(2026, 12, 31, tzinfo=UTC)
KODEKLOUD = Competitor(name="KodeKloud", website="https://kodekloud.com/", about="Labs.")
BACKER = Investor.model_validate(
    {
        "name": "Northwind Ventures",
        "backs": [{"competitor": "KodeKloud", "source": "news", "url": "https://news.example/a"}],
    }
)


@pytest.fixture(autouse=True)
def no_write_ahead(monkeypatch):
    async def nothing(run_id, user_id):
        return None

    monkeypatch.setattr(write_ahead, "queue", nothing)


def customer(name: str, rank: int = 1, **over) -> Customer:
    return Customer.model_validate(
        {
            "kind": "company",
            "name": name,
            "url": f"https://{name.lower()}.example",
            "customer_type": "moving-to-containers",
            "why": "Hiring for Docker",
            "rank": rank,
            "proof": [{"quote": "We use Docker", "url": "https://jobs.example/1"}],
            "contact": {"route": "none"},
            **over,
        }
    )


async def _finish(db_session, user_id, run, body: FounderResultBody) -> None:
    await results_db.save_founder_result(
        db_session, user_id=user_id, pipeline_run_id=run.id, result=body.model_dump(mode="json")
    )
    run.status, run.finished_at = "completed", datetime.now(UTC)
    await db_session.commit()


async def _searched(db_session, email: str, body: FounderResultBody):
    user_id = await make_user(db_session, email)
    goal, run = await _start(db_session, user_id)
    await _finish(db_session, user_id, run, body)
    return user_id, goal, UUID(run.subject)


async def _more(db_session, user_id, goal, product_id, task):
    run = await search_controls.find_more(
        db_session, user_id=user_id, goal_id=goal.id, product_id=product_id, task=task
    )
    # Every row of one test transaction is created at the same moment.
    run.created_at += timedelta(minutes=1)
    await db_session.commit()
    return run


# What is sent


async def test_a_check_sends_the_unchecked_companies_and_joins_the_list(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
):
    _patch_session_factory(monkeypatch, db_session)
    listed = FounderResultBody(
        customers=[
            customer("Decided", 1),
            customer("Acme", 2, checked=False, phone="+1 555 0100"),
            customer("Globex", 3, checked=False, why="Write to jobs@globex.example"),
        ],
        competitors=[KODEKLOUD],
    )
    user_id, goal, product_id = await _searched(db_session, "check@founder.test", listed)
    run = await _more(db_session, user_id, goal, product_id, "check")
    kept = customer("Acme", 1, why="They run everything in Docker").model_dump(mode="json")
    fake = FakeSourcing(_search_body(str(run.id), customers=[kept]))
    _use_sourcing(monkeypatch, fake)

    await job_module.find_customers_job({}, str(run.id), str(user_id), str(goal.id))

    [sent] = fake.sent
    assert sent["task"] == "check"
    assert [(c["name"], c["why"]) for c in sent["check"]] == [
        ("Acme", "Hiring for Docker"),
        # Sourcing refuses a brief with an email address in it.
        ("Globex", ""),
    ]
    assert [c["name"] for c in sent["known_competitors"]] == ["KodeKloud"]
    assert sent["rules"]
    assert "@" not in json.dumps(sent["check"])
    result = await _read(db_session, user_id, goal, run)
    # Globex was no fit, so it left the list.
    assert {c.name: c.checked for c in result.customers} == {"Decided": True, "Acme": True}
    acme = next(c for c in result.customers if c.name == "Acme")
    assert (acme.why, acme.phone) == ("They run everything in Docker", "+1 555 0100")
    assert len(acme.found_in) == 2
    assert [s.task for s in result.searches] == ["check", "all"]
    # Nothing is left to check, and a company counts once somebody read it.
    with pytest.raises(AppError) as refused:
        await _more(db_session, user_id, goal, product_id, "check")
    assert refused.value.code == "founder_nothing_to_search"
    counted = await founder_runs.found_between(
        db_session,
        user_id=user_id,
        product_id=product_id,
        since=datetime(2020, 1, 1, tzinfo=UTC),
        until=datetime.now(UTC),
    )
    assert counted == 2
    titles = [
        event.title
        for event in (
            await reporting.read_history(db_session, user_id=user_id, goal_id=goal.id)
        ).events
    ]
    assert titles[:2] == ["Checked 2 companies", "Found 1 company"]


async def test_more_competitors_says_which_ones_are_known(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
):
    _patch_session_factory(monkeypatch, db_session)
    listed = FounderResultBody(customers=[customer("Acme")], competitors=[KODEKLOUD])
    user_id, goal, product_id = await _searched(db_session, "more@founder.test", listed)
    run = await _more(db_session, user_id, goal, product_id, "competitors")
    newer = {"name": "Killercoda", "website": "https://killercoda.example", "about": "Labs."}
    fake = FakeSourcing(_search_body(str(run.id), competitors=[newer]))
    _use_sourcing(monkeypatch, fake)

    await job_module.find_customers_job({}, str(run.id), str(user_id), str(goal.id))

    [sent] = fake.sent
    assert (sent["task"], "check" in sent, "rules" in sent) == ("competitors", False, False)
    assert [c["name"] for c in sent["known_competitors"]] == ["KodeKloud"]
    result = await _read(db_session, user_id, goal, run)
    assert result.task == "competitors"
    assert [c.name for c in result.competitors] == ["Killercoda", "KodeKloud"]
    assert [c.name for c in result.customers] == ["Acme"]


async def test_more_investors_starts_with_the_competitors_without_one(db_session, queue):  # noqa: F811
    other = Competitor(name="Killercoda", website="https://killercoda.example", about="Labs.")
    listed = FounderResultBody(competitors=[KODEKLOUD, other], investors=[BACKER])
    user_id, goal, product_id = await _searched(db_session, "money@founder.test", listed)

    run = await _more(db_session, user_id, goal, product_id, "investors")
    ask = search_ask.stored(run.params)
    assert [c.name for c in ask.known_competitors] == ["Killercoda", "KodeKloud"]

    await _finish(db_session, user_id, run, FounderResultBody(investors=[BACKER]))
    result = await _read(db_session, user_id, goal, run)
    assert result.notes == [search_ask.NO_NEW_INVESTOR]
    assert [i.name for i in result.investors] == ["Northwind Ventures"]


async def test_investors_need_a_competitor_first(db_session, queue):  # noqa: F811
    user_id, goal, product_id = await _searched(
        db_session, "none@founder.test", FounderResultBody()
    )
    with pytest.raises(AppError) as refused:
        await _more(db_session, user_id, goal, product_id, "investors")
    assert refused.value.code == "founder_nothing_to_search"


async def test_one_search_at_a_time_and_never_another_kind_in_its_place(db_session, queue):  # noqa: F811
    listed = FounderResultBody(competitors=[KODEKLOUD])
    user_id, goal, product_id = await _searched(db_session, "one@founder.test", listed)
    await _more(db_session, user_id, goal, product_id, "competitors")

    for again in (
        _more(db_session, user_id, goal, product_id, "competitors"),
        _search(db_session, user_id, goal, product_id),
    ):
        with pytest.raises(AppError) as refused:
            await again
        assert refused.value.code == "search_running"


async def test_another_user_cannot_ask_for_more(db_session, queue):  # noqa: F811
    listed = FounderResultBody(competitors=[KODEKLOUD])
    _, goal, product_id = await _searched(db_session, "owner@founder.test", listed)
    stranger = await make_user(db_session, "stranger@founder.test")
    with pytest.raises(AppError) as refused:
        await _more(db_session, stranger, goal, product_id, "competitors")
    assert refused.value.status_code == 404


async def test_a_full_search_sends_only_the_rules_next_to_what_it_always_sent(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "full@founder.test")
    goal, run = await _start(db_session, user_id)
    fake = FakeSourcing(_search_body(str(run.id)))
    _use_sourcing(monkeypatch, fake)

    await job_module.find_customers_job({}, str(run.id), str(user_id), str(goal.id))

    [sent] = fake.sent
    assert {"task", "check", "known_competitors"}.isdisjoint(sent)
    assert any("Docker" in rule["words"] for rule in sent["rules"])
    assert await founder_service.get_latest_run(
        db_session, user_id=user_id, goal_id=goal.id, product_id=UUID(run.subject)
    )


# How the lists read


def _check(run_id, asked: list[Customer], kept: list[Customer], decided=True) -> FinishedSearch:
    return FinishedSearch(
        run_id,
        NOW,
        FounderResultBody(customers=kept),
        task="check",
        asked={search_history._name_key(c.name): search_history.customer_key(c) for c in asked},
        decided=decided,
    )


def test_a_stopped_check_removes_nobody():
    acme, globex = customer("Acme", 1, checked=False), customer("Globex", 2, checked=False)
    first = FinishedSearch(uuid4(), NOW, FounderResultBody(customers=[acme, globex]))
    stopped = _check(uuid4(), [acme, globex], [customer("Acme")], decided=False)

    names = {c.name: c.checked for c in combine([stopped, first]).customers}
    assert names == {"Acme": True, "Globex": False}


def test_a_company_read_at_a_new_address_is_still_the_same_one():
    acme = customer("Acme", 1, checked=False)
    first = FinishedSearch(uuid4(), NOW, FounderResultBody(customers=[acme]))
    moved = customer("Acme", 1, url="https://acme-labs.example")

    [only] = combine([_check(uuid4(), [acme], [moved]), first]).customers
    assert (only.checked, only.url) == (True, "https://acme.example")


def test_an_unchecked_copy_never_replaces_a_checked_one_and_comes_after():
    first = FinishedSearch(uuid4(), NOW, FounderResultBody(customers=[customer("Acme")]))
    newer = FinishedSearch(
        uuid4(),
        NOW,
        FounderResultBody(
            customers=[customer("Acme", 1, checked=False), customer("Beta", 2, checked=False)]
        ),
    )
    listed = combine([newer, first]).customers
    assert [(c.name, c.checked) for c in listed] == [("Acme", True), ("Beta", False)]


def test_a_company_nobody_checked_gets_no_message_written_ahead():
    contact = {
        "route": "email",
        "person": {"name": "Sam Lee", "source_url": "u", "own_site": True},
        "email": {"value": "sam@acme.example", "status": "verified"},
    }
    assert write_ahead.can_be_sent(customer("Acme", contact=contact))
    assert not write_ahead.can_be_sent(customer("Acme", contact=contact, checked=False))


def test_the_new_routes_need_a_sign_in():
    client = TestClient(app)
    base = f"/api/goals/{uuid4()}/founder/products/{uuid4()}"
    assert client.post(f"{base}/customers/more", json={"task": "check"}).status_code == 401
    assert client.post(f"{base}/checks/preview", json={"checks": []}).status_code == 401
