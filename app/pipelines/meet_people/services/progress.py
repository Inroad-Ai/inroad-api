"""What a meet people run is doing, as sourcing reports it, kept in Redis
so the run read can show it. Stage names, states and counts only, never a
page's text or a person. Read only after a user-scoped run lookup."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from app.pipelines.meet_people.schemas.meet import MeetProgressStep

logger = logging.getLogger(__name__)

KEY = "meet-people:progress:{}"
TTL_SECONDS = 2 * 60 * 60


def clean(events: list[dict[str, Any]]) -> list[MeetProgressStep]:
    """One step per stage, in order, each at its latest state."""
    steps: dict[str, MeetProgressStep] = {}
    for event in events:
        try:
            step = MeetProgressStep.model_validate(event)
        except ValueError:
            continue
        steps[step.stage] = step
    return list(steps.values())


def totals(steps: list[MeetProgressStep], name: str) -> int:
    """The highest count any step gave, so a live number never goes down."""
    return max((step.counts.get(name, 0) for step in steps), default=0)


async def store(
    redis: Any,
    run_id: UUID,
    events: list[dict[str, Any]],
    before: dict[str, int] | None = None,
) -> None:
    """The latest list replaces the last one. `before` is what earlier rounds
    counted, since sourcing counts each round from zero. Never fails the run."""
    if redis is None or not events:
        return
    before = before or {}
    try:
        steps = clean(events)
        for step in steps:
            names = before.keys() | step.counts.keys()
            step.counts = {n: before.get(n, 0) + step.counts.get(n, 0) for n in names}
        body = json.dumps([s.model_dump() for s in steps])
        await redis.set(KEY.format(run_id), body, ex=TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001 - progress is a view, the run goes on
        logger.warning("meet people progress not stored: %s", type(exc).__name__)


async def read(redis: Any, run_id: UUID) -> list[MeetProgressStep]:
    """An empty list when Redis has nothing or cannot be read."""
    try:
        raw = await redis.get(KEY.format(run_id))
        if raw is None:
            return []
        return clean(json.loads(raw.decode() if isinstance(raw, bytes) else raw))
    except Exception as exc:  # noqa: BLE001 - the run reads without its progress
        logger.warning("meet people progress unreadable: %s", type(exc).__name__)
        return []
