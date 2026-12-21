"""Read my site: starting a read of the founder's website, the job that asks
sourcing and keeps the suggested rows, and reading them back. The product on
the product never changes here."""

from __future__ import annotations

import json
from uuid import UUID, uuid4

import pytest

from app.journeys.founder import service as founder_service
from app.pipelines.founder_customers.core.errors import FounderSearchFailed
from app.pipelines.founder_customers.jobs import read_product as job_module
from app.pipelines.founder_customers.services import product_reads
from tests.founder_customers.test_runs import (  # noqa: F401
    PROFILE,
    FakeSourcing,
    _first_product,
    _goal,
    _patch_session_factory,
    _use_sourcing,
    client,
    queue,
)
from tests.helpers import make_user

READ_ID = "7d2b7c63-1d9b-4f1e-8b5a-4c8e4f1f3c22"
WEBSITE = "https://olostep.com/"
SUGGESTED = {
    "product": {
        "price": {"value": "From $9 a month", "quote": "Plans start at $9", "url": WEBSITE},
        "segments": [{"name": "AI agent builders", "why": "Live web data", "quote": "", "url": ""}],
        "a_field_sourcing_added_later": True,
    },
    "pages": [{"url": WEBSITE, "title": "Olostep", "page_type": "home"}],
    "notes": [],
}


def _read_body(request_id: str, status: str = "completed", **extra) -> dict:
    return {
        "id": READ_ID,
        "request_id": request_id,
        "website": WEBSITE,
        "status": status,
        "created_at": "2026-12-17T10:00:00Z",
        "started_at": "2026-12-17T10:00:00Z",
        "completed_at": None if status == "pending" else "2026-12-17T10:00:40Z",
        "error": None,
        "product": None,
        "pages": [],
        "notes": [],
        "usage": None,
        **extra,
    }


async def _start(db_session, user_id, intent=None):
    goal = await _goal(db_session, user_id, intent=intent)
    product = await _first_product(db_session, user_id, goal)
    run = await founder_service.start_product_read(
        db_session, user_id=user_id, goal_id=goal.id, product_id=product.id, website=WEBSITE
    )
    return goal, run


async def _latest(db_session, user_id, goal, run):
    return await founder_service.get_latest_product_read(
        db_session, user_id=user_id, goal_id=goal.id, product_id=UUID(run.subject)
    )


async def test_starting_queues_a_read_without_touching_the_product(db_session, queue):  # noqa: F811
    user_id = await make_user(db_session, "read-start@example.com")
    goal, run = await _start(db_session, user_id, intent={})

    assert run.kind == product_reads.KIND and run.params == {"website": WEBSITE}
    assert queue.enqueued[-1][0] == "read_product_job"
    product = await _first_product(db_session, user_id, goal)
    assert run.subject == str(product.id) and product.intent.product is None


async def test_a_second_start_returns_the_read_in_flight(db_session, queue):  # noqa: F811
    user_id = await make_user(db_session, "read-twice@example.com")
    goal, run = await _start(db_session, user_id)

    again = await founder_service.start_product_read(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        product_id=UUID(run.subject),
        website=WEBSITE,
    )

    assert again.id == run.id


async def test_the_job_keeps_the_suggested_rows(db_session, queue, monkeypatch):  # noqa: F811
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "read-job@example.com")
    goal, run = await _start(db_session, user_id)
    fake = FakeSourcing(_read_body(str(run.id), "pending"), _read_body(str(run.id), **SUGGESTED))
    _use_sourcing(monkeypatch, fake)

    await job_module.read_product_job({}, str(run.id), str(user_id), str(goal.id))

    latest = await _latest(db_session, user_id, goal, run)
    assert latest.status == "completed" and latest.website == WEBSITE
    assert latest.product is not None and latest.product.price.value == "From $9 a month"
    assert latest.product.segments[0].quote == ""
    assert latest.pages[0].page_type == "home"
    [sent] = fake.sent
    assert sent == {"request_id": str(run.id), "website": WEBSITE}
    assert "read-job" not in json.dumps(sent)


async def test_a_failed_read_fails_the_run(db_session, queue, monkeypatch):  # noqa: F811
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, "read-fail@example.com")
    goal, run = await _start(db_session, user_id)
    failed = _read_body(
        str(run.id), "failed", error={"code": "deadline_exceeded", "message": "Too slow."}
    )
    _use_sourcing(monkeypatch, FakeSourcing(failed))

    with pytest.raises(FounderSearchFailed):
        await job_module.read_product_job({}, str(run.id), str(user_id), str(goal.id))

    latest = await _latest(db_session, user_id, goal, run)
    assert (latest.status, latest.product) == ("failed", None)


def test_a_read_over_http_needs_a_token_and_a_website(client):  # noqa: F811
    path = f"/api/goals/{uuid4()}/founder/products/{uuid4()}/product-read"
    assert client.post(path, json={}).status_code == 401
