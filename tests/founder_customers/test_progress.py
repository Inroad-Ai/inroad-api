"""A founder watches the customer search as it runs: the job relays what
sourcing reports stage by stage, and the run reads back with it while it is
still going."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from app.pipelines.founder_customers.services import founder_progress, founder_search
from tests.founder_customers.test_runs import (
    SEARCH_ID,
    FakeSourcing,
    _read,
    _search_body,
    _start,
    _use_sourcing,
    queue,  # noqa: F401
)
from tests.helpers import make_user

RUNNING = [
    {"stage": "competitors", "state": "started", "label": "Looking for products like yours"},
]
DONE = [
    *RUNNING,
    {
        "stage": "competitors",
        "state": "done",
        "label": "Looking for products like yours",
        "detail": "1 competitor found: KodeKloud",
    },
]


class _Redis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.values[key] = value

    async def get(self, key: str) -> Any:
        return self.values.get(key)


async def test_each_poll_passes_on_what_sourcing_reports(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
):
    seen: list[list[dict]] = []

    async def remember(events: list[dict]) -> None:
        seen.append(events)

    user_id = await make_user(db_session, "progress-poll@example.com")
    _goal, run = await _start(db_session, user_id)
    fake = FakeSourcing(
        _search_body(str(run.id), "running"),  # the read before waiting
        _search_body(str(run.id), "running", progress=RUNNING),
        _search_body(str(run.id), "completed", progress=DONE),
    )
    _use_sourcing(monkeypatch, fake)
    client = founder_search.open_client()
    first = await client.get_customer_search(UUID(SEARCH_ID))

    await founder_search.wait_for_search(client, first, on_progress=remember)

    assert seen == [RUNNING, DONE]


async def test_a_running_search_reads_back_with_its_progress(
    db_session,
    queue,  # noqa: F811
    monkeypatch,
):
    redis = _Redis()
    monkeypatch.setattr(founder_progress, "get_arq_pool", lambda: redis)
    user_id = await make_user(db_session, "progress-read@example.com")
    goal, run = await _start(db_session, user_id)

    await founder_progress.save(run.id, DONE)
    result = await _read(db_session, user_id, goal, run)

    assert [e["stage"] for e in result.progress] == ["competitors", "competitors"]
    assert result.progress[1]["detail"] == "1 competitor found: KodeKloud"
