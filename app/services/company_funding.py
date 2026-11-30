"""Real funding for the companies a user saved, from sourcing's funding
index (the legacy research text is only a fallback). One read of the recent
window serves a whole list: the index has no filter by domain, so the window
is fetched once, indexed by domain and kept in-process for a few minutes.
Best effort: any failure or a slow index means no funding, never a slow or
broken list."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import TypeVar

from app.schemas.company import CompanyOut, FundingRoundOut
from app.schemas.sourcing import SourcingFundingRound
from app.services.sourcing_client import SourcingClient, SourcingError

logger = logging.getLogger(__name__)

# Older money is not "current": never shown as funding.
MAX_AGE = timedelta(days=548)
CACHE_TTL_SECONDS = 300.0
# After a failure, how long before the index is asked again: a down index
# must not cost every list view the timeout.
FAILURE_BACKOFF_SECONDS = 30.0
FETCH_TIMEOUT_SECONDS = 3.0
MAX_ROUNDS_READ = 100  # the index's page size cap

T = TypeVar("T", bound=CompanyOut)


class _Window:
    """The latest round per domain, valid until `expires`."""

    def __init__(self) -> None:
        self.rounds: dict[str, FundingRoundOut] = {}
        self.expires = 0.0
        self.lock = asyncio.Lock()

    def clear(self) -> None:
        self.rounds = {}
        self.expires = 0.0


_window = _Window()


def clear_cache() -> None:
    _window.clear()


def format_amount(amount_usd: int) -> str:
    for size, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if amount_usd >= size:
            value = f"{amount_usd / size:.1f}".removesuffix(".0")
            return f"${value}{suffix}"
    return f"${amount_usd}"


def label(stage: str | None, amount_usd: int | None) -> str | None:
    """'Series A, $12M'; 'Raised $12M' without a stage; just the stage
    without an amount; None when the index knows neither."""
    name = (stage or "").replace("_", " ").strip()
    if name.islower():
        name = name.title()
    amount = format_amount(amount_usd) if amount_usd and amount_usd > 0 else None
    if name and amount:
        return f"{name}, {amount}"
    if amount:
        return f"Raised {amount}"
    return name or None


def to_round(funding: SourcingFundingRound, *, today: date) -> FundingRoundOut | None:
    if today - funding.announced_on > MAX_AGE:
        return None
    text = label(funding.stage, funding.amount_usd)
    if text is None:
        return None
    return FundingRoundOut(
        label=text,
        announced_on=funding.announced_on,
        source=funding.sources[0].provider if funding.sources else None,
    )


async def attach(
    items: Sequence[T],
    *,
    client_factory: Callable[[], SourcingClient] = SourcingClient.from_settings,
) -> list[T]:
    """Each company with its funding_round: the index's latest round for its
    domain, else its profile's funding note, else null."""
    rounds = await _recent_rounds(client_factory) if items else {}
    return [
        item.model_copy(update={"funding_round": rounds.get(item.domain.lower()) or _note(item)})
        for item in items
    ]


def _note(item: CompanyOut) -> FundingRoundOut | None:
    text = (item.profile.funding or "").strip() if item.profile else ""
    return FundingRoundOut(label=text) if text else None


async def _recent_rounds(
    client_factory: Callable[[], SourcingClient],
) -> dict[str, FundingRoundOut]:
    async with _window.lock:
        if time.monotonic() < _window.expires:
            return _window.rounds
        try:
            found = await asyncio.wait_for(_fetch(client_factory), FETCH_TIMEOUT_SECONDS)
        except (SourcingError, TimeoutError) as exc:
            logger.info(
                "funding.unavailable", extra={"extra_fields": {"error": type(exc).__name__}}
            )
            _window.rounds = {}
            _window.expires = time.monotonic() + FAILURE_BACKOFF_SECONDS
            return {}
        _window.rounds = found
        _window.expires = time.monotonic() + CACHE_TTL_SECONDS
        return found


async def _fetch(client_factory: Callable[[], SourcingClient]) -> dict[str, FundingRoundOut]:
    client = client_factory()  # SourcingNotConfigured is a SourcingError
    today = datetime.now(UTC).date()
    try:
        page = await client.list_funding_rounds(since=today - MAX_AGE, limit=MAX_ROUNDS_READ)
    finally:
        await client.aclose()
    latest: dict[str, FundingRoundOut] = {}
    for funding in sorted(page.items, key=lambda f: f.announced_on):  # newest wins
        found = to_round(funding, today=today)
        if found is not None:
            latest[funding.domain.lower()] = found
    return latest
