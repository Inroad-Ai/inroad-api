"""Real funding for the companies a user saved, from sourcing's funding
index (the legacy research text is only a fallback). One read of the recent
window serves a whole list: the index has no filter by domain, so the window
is fetched once, indexed by domain and kept in-process for a few minutes.
After that the last window still answers while one background read replaces it,
so only a process's first list can wait, and only briefly. Best effort: any
failure or a slow index means no funding, never a slow or broken list."""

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
# How long a list waits when there is no window at all yet. The read goes on without it.
FIRST_WAIT_SECONDS = 0.3
# A window this far past its time is not shown: the index has been down too long.
MAX_STALE_SECONDS = 3600.0
MAX_ROUNDS_READ = 100  # the index's page size cap

T = TypeVar("T", bound=CompanyOut)


class _Window:
    """The latest round per domain: read again after `expires`, not shown after
    `stale_until`. `reading` is the one read on its way, shared by every list."""

    def __init__(self) -> None:
        self.rounds: dict[str, FundingRoundOut] = {}
        self.expires = 0.0
        self.stale_until = 0.0
        self.reading: asyncio.Task[None] | None = None


_window = _Window()


def clear_cache() -> None:
    global _window
    _window = _Window()


async def shutdown() -> None:
    """Stops a read still on its way, so the process can end."""
    reading = _window.reading
    if reading is not None and not reading.done():
        reading.cancel()
        await asyncio.gather(reading, return_exceptions=True)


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
    now = time.monotonic()
    if now >= _window.expires and (_window.reading is None or _window.reading.done()):
        _window.reading = asyncio.create_task(_read_again(client_factory))
    if now < _window.stale_until or _window.reading is None:
        return _window.rounds
    # Nothing to show yet. wait() never cancels the read, which the next list may use.
    await asyncio.wait({_window.reading}, timeout=FIRST_WAIT_SECONDS)
    return _window.rounds if time.monotonic() < _window.stale_until else {}


async def _read_again(client_factory: Callable[[], SourcingClient]) -> None:
    """Replaces the window. A failure keeps the last one and backs off."""
    window = _window
    try:
        found = await asyncio.wait_for(_fetch(client_factory), FETCH_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - nobody awaits this: say so and carry on
        known = isinstance(exc, SourcingError | TimeoutError)
        logger.log(
            logging.INFO if known else logging.WARNING,
            "funding.unavailable",
            extra={"extra_fields": {"error": type(exc).__name__}},
        )
        window.expires = time.monotonic() + FAILURE_BACKOFF_SECONDS
        return
    window.rounds = found
    window.expires = time.monotonic() + CACHE_TTL_SECONDS
    window.stale_until = window.expires + MAX_STALE_SECONDS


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
