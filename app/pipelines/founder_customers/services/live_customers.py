"""What a running search has found so far, as sourcing reports it on each read:
the customers, and the competitors and investors once their steps are done.
Kept in Redis for the run, so the founder sees them before the search ends.
Only read while the run is going; the saved result replaces them, and a failed
run never shows them."""

from __future__ import annotations

import logging
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from app.core.arq_pool import get_arq_pool
from app.pipelines.founder_customers.schemas.founder import (
    Competitor,
    Customer,
    FounderResultBody,
    Investor,
)

logger = logging.getLogger(__name__)

# Longer than any search; only read while the run is going.
_TTL_SECONDS = 2 * 60 * 60
_CUSTOMERS = TypeAdapter(list[Customer])


def _key(run_id: UUID) -> str:
    return f"inroad:founder-live:{run_id}"


def _market_key(run_id: UUID) -> str:
    return f"inroad:founder-live-market:{run_id}"


async def save(run_id: UUID, customers: list[Customer]) -> None:
    await get_arq_pool().set(
        _key(run_id), _CUSTOMERS.dump_json(customers).decode(), ex=_TTL_SECONDS
    )


async def load(run_id: UUID) -> list[Customer]:
    raw = await get_arq_pool().get(_key(run_id))
    if not raw:
        return []
    try:
        return _CUSTOMERS.validate_json(raw)
    except ValidationError:
        # A value from an older shape is only a view; the saved result follows.
        return []


async def save_market(
    run_id: UUID, competitors: list[Competitor], investors: list[Investor]
) -> None:
    found = FounderResultBody(competitors=competitors, investors=investors)
    await get_arq_pool().set(_market_key(run_id), found.model_dump_json(), ex=_TTL_SECONDS)


async def load_all(run_id: UUID) -> FounderResultBody | None:
    """Everything found so far, or None when there is nothing yet."""
    customers = await load(run_id)
    raw = await get_arq_pool().get(_market_key(run_id))
    try:
        found = FounderResultBody.model_validate_json(raw) if raw else FounderResultBody()
    except ValidationError:
        found = FounderResultBody()
    if not customers and not found.competitors and not found.investors:
        return None
    return found.model_copy(update={"customers": customers})


async def show(run_id: UUID, result: FounderResultBody) -> None:
    """Best effort: a view only, and the saved result follows."""
    try:
        if result.customers:
            await save(run_id, result.customers)
        if result.competitors or result.investors:
            await save_market(run_id, result.competitors, result.investors)
    except Exception:  # noqa: BLE001 - never fails the search
        logger.warning("founder live results not saved", exc_info=True)
