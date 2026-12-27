"""The customers a running search has found so far, as sourcing reports them
on each read: kept in Redis for the run, so the founder sees customers before
the search ends. Only read while the run is going; the saved result replaces
them, and a failed run never shows them."""

from __future__ import annotations

from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from app.core.arq_pool import get_arq_pool
from app.pipelines.founder_customers.schemas.founder import Customer

# Longer than any search; only read while the run is going.
_TTL_SECONDS = 2 * 60 * 60
_CUSTOMERS = TypeAdapter(list[Customer])


def _key(run_id: UUID) -> str:
    return f"inroad:founder-live:{run_id}"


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
