"""Funding on the companies list (services/company_funding.py): the
funding index behind httpx.MockTransport, read once for the whole list."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.schemas.company import CompanyOut
from app.schemas.sourcing import SourcingFundingRounds
from app.services import company_funding as cf
from app.services import sourcing_client as sc

TODAY = datetime.now(UTC).date()
NOW = datetime.now(UTC)


def round_(domain: str, days_ago: int, **fields: Any) -> dict[str, Any]:
    return {
        "round_id": str(uuid4()),
        "domain": domain,
        "stage": "Series A",
        "amount_usd": 12_000_000,
        "announced_on": (TODAY - timedelta(days=days_ago)).isoformat(),
        "date_basis": "publication",
        "sources": [
            {
                "signal_id": str(uuid4()),
                "provider": "first_party",
                "url": "https://x.test",
                "title": "t",
            }
        ],
        **fields,
    }


def company(domain: str, funding: str | None = None) -> CompanyOut:
    return CompanyOut(
        id=uuid4(),
        domain=domain,
        stage="researched",
        created_at=NOW,
        updated_at=NOW,
        profile_json={"funding": funding} if funding else None,  # type: ignore[call-arg]
    )


def factory_for(items: list[dict[str, Any]] | None = None, status: int = 200):
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if status != 200:
            return httpx.Response(status, json={"error": {"code": "down"}})
        return httpx.Response(200, content=json.dumps({"items": items or [], "next_cursor": None}))

    async def tokens(*, audience: str, scope: str) -> str:
        return "t"

    async def no_sleep(_: float) -> None:
        return None

    def factory() -> sc.SourcingClient:
        return sc.SourcingClient(
            "http://127.0.0.1:8001",
            tokens,
            http=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
            sleep=no_sleep,
            max_attempts=1,
        )

    return factory, requests


@pytest.mark.parametrize(
    ("stage", "amount", "expected"),
    [
        ("Series A", 12_000_000, "Series A, $12M"),
        ("seed", 2_500_000, "Seed, $2.5M"),
        ("series_b", 1_000_000_000, "Series B, $1B"),
        (None, 12_000_000, "Raised $12M"),
        ("Seed", None, "Seed"),
        (None, 750_000, "Raised $750K"),
        (None, None, None),
        ("", 0, None),
    ],
)
def test_the_label_is_plain_english(stage, amount, expected):
    assert cf.label(stage, amount) == expected


async def test_a_list_makes_one_call_and_maps_each_company_by_domain():
    factory, requests = factory_for([round_("acme.com", 10), round_("beta.io", 40, stage=None)])
    items = [company("acme.com"), company("BETA.io"), company("none.dev")] + [
        company(f"c{i}.com") for i in range(7)
    ]

    result = await cf.attach(items, client_factory=factory)
    again = await cf.attach(items, client_factory=factory)

    assert len(requests) == 1  # one read for ten companies, and the next list is cached
    acme, beta, none = result[:3]
    assert acme.funding_round is not None
    assert (acme.funding_round.label, acme.funding_round.source) == (
        "Series A, $12M",
        "first_party",
    )
    assert acme.funding_round.announced_on == TODAY - timedelta(days=10)
    assert beta.funding_round is not None and beta.funding_round.label == "Raised $12M"
    assert none.funding_round is None
    assert [r.funding_round for r in again] == [r.funding_round for r in result]


async def test_the_newest_round_of_a_company_wins():
    factory, _ = factory_for(
        [round_("acme.com", 300, stage="Seed", amount_usd=2_000_000), round_("acme.com", 20)]
    )

    [result] = await cf.attach([company("acme.com")], client_factory=factory)

    assert result.funding_round is not None
    assert result.funding_round.label == "Series A, $12M"


async def test_a_round_older_than_eighteen_months_is_not_current():
    factory, _ = factory_for([round_("old.com", 600)])

    [result] = await cf.attach([company("old.com")], client_factory=factory)

    assert result.funding_round is None


async def test_the_since_date_is_the_eighteen_month_window():
    factory, requests = factory_for([])

    await cf.attach([company("acme.com")], client_factory=factory)

    assert f"since={(TODAY - cf.MAX_AGE).isoformat()}" in str(requests[0].url)


async def test_the_profile_note_is_the_fallback():
    factory, _ = factory_for([round_("acme.com", 5)])

    result = await cf.attach(
        [company("acme.com", "old note"), company("other.com", "Raised a seed round")],
        client_factory=factory,
    )

    assert result[0].funding_round is not None
    assert result[0].funding_round.label == "Series A, $12M"  # the index wins
    assert result[1].funding_round is not None
    assert (result[1].funding_round.label, result[1].funding_round.announced_on) == (
        "Raised a seed round",
        None,
    )


async def test_sourcing_down_leaves_the_fallback_and_is_not_retried_at_once():
    factory, requests = factory_for(status=503)

    result = await cf.attach([company("a.com", "Seed"), company("b.com")], client_factory=factory)
    await cf.attach([company("a.com")], client_factory=factory)

    assert [r.funding_round.label if r.funding_round else None for r in result] == ["Seed", None]
    assert len(requests) == 1


async def test_sourcing_not_configured_fails_soft():
    def not_configured() -> sc.SourcingClient:
        raise sc.SourcingNotConfigured("unset")

    [result] = await cf.attach([company("a.com")], client_factory=not_configured)

    assert result.funding_round is None


async def test_a_slow_index_times_out_without_breaking_the_list(monkeypatch):
    monkeypatch.setattr(cf, "FETCH_TIMEOUT_SECONDS", 0.05)

    class Slow:
        async def list_funding_rounds(self, **_: Any):
            import asyncio

            await asyncio.sleep(1)

        async def aclose(self) -> None:
            return None

    [result] = await cf.attach([company("a.com")], client_factory=lambda: Slow())  # type: ignore[arg-type,return-value]

    assert result.funding_round is None


async def test_an_empty_list_asks_nobody():
    factory, requests = factory_for([])

    assert await cf.attach([], client_factory=factory) == []
    assert requests == []


class Held:
    """An index whose answer waits until it is let go."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.go = asyncio.Event()
        self.calls = 0
        self._items = items

    def __call__(self) -> Held:
        return self

    async def list_funding_rounds(self, **_: Any) -> SourcingFundingRounds:
        self.calls += 1
        await self.go.wait()
        return SourcingFundingRounds.model_validate({"items": self._items, "next_cursor": None})

    async def aclose(self) -> None:
        return None


async def test_an_old_window_answers_at_once_while_one_read_replaces_it():
    factory, _ = factory_for([round_("acme.com", 30, stage="Seed")])
    await cf.attach([company("acme.com")], client_factory=factory)
    cf._window.expires = 0.0
    held = Held([round_("acme.com", 2)])

    lists = [await cf.attach([company("acme.com")], client_factory=held) for _ in range(5)]  # type: ignore[arg-type]
    assert {r.funding_round.label for [r] in lists if r.funding_round} == {"Seed, $12M"}

    held.go.set()
    await cf._window.reading  # type: ignore[misc]
    [after] = await cf.attach([company("acme.com")], client_factory=held)  # type: ignore[arg-type]
    assert after.funding_round is not None and after.funding_round.label == "Series A, $12M"
    assert held.calls == 1


async def test_the_first_lists_share_one_read_and_do_not_wait_for_a_slow_one(monkeypatch):
    monkeypatch.setattr(cf, "FIRST_WAIT_SECONDS", 0.01)
    held = Held([round_("acme.com", 2)])

    lists = await asyncio.gather(
        *(cf.attach([company("acme.com")], client_factory=held) for _ in range(5))  # type: ignore[arg-type]
    )
    assert [r.funding_round for [r] in lists] == [None] * 5

    held.go.set()  # the read was not given up on: the next list has it
    await cf._window.reading  # type: ignore[misc]
    [after] = await cf.attach([company("acme.com")], client_factory=held)  # type: ignore[arg-type]
    assert after.funding_round is not None
    assert held.calls == 1


async def test_a_failed_read_keeps_the_last_window_until_it_is_too_old():
    factory, _ = factory_for([round_("acme.com", 5)])
    await cf.attach([company("acme.com")], client_factory=factory)
    down, _ = factory_for(status=503)
    cf._window.expires = 0.0

    await cf.attach([company("acme.com")], client_factory=down)
    await cf._window.reading  # type: ignore[misc]
    [kept] = await cf.attach([company("acme.com")], client_factory=down)
    assert kept.funding_round is not None

    cf._window.stale_until = 0.0
    [gone] = await cf.attach([company("acme.com")], client_factory=down)
    assert gone.funding_round is None


async def test_shutdown_stops_a_read_on_its_way(monkeypatch):
    monkeypatch.setattr(cf, "FIRST_WAIT_SECONDS", 0.01)
    held = Held([])
    await cf.attach([company("acme.com")], client_factory=held)  # type: ignore[arg-type]

    await cf.shutdown()

    assert cf._window.reading is not None and cf._window.reading.cancelled()
