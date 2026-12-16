"""What a running customer search is doing, as sourcing reports it stage by
stage: kept in Redis for the run while it goes, so the founder watches the
search instead of a timer."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from app.core.arq_pool import get_arq_pool

# Longer than any search; only read while the run is going.
_TTL_SECONDS = 2 * 60 * 60


def _key(run_id: UUID) -> str:
    return f"inroad:founder-progress:{run_id}"


async def save(run_id: UUID, events: list[dict[str, Any]]) -> None:
    await get_arq_pool().set(_key(run_id), json.dumps(events), ex=_TTL_SECONDS)


async def load(run_id: UUID) -> list[dict[str, Any]]:
    raw = await get_arq_pool().get(_key(run_id))
    if not raw:
        return []
    events = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
    return events if isinstance(events, list) else []
