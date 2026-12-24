"""Who a running search has found so far, kept in Redis so the run read can
show them before scoring. Public details only, read after a user-scoped run
lookup."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from app.pipelines.meet_people.schemas.meet import Candidate, MeetPreviewPerson
from app.pipelines.meet_people.schemas.sourcing import SourcingFoundPerson
from app.pipelines.meet_people.services import gates

logger = logging.getLogger(__name__)

KEY = "meet-people:preview:{}"
TTL_SECONDS = 2 * 60 * 60


def _named(person: SourcingFoundPerson) -> bool:
    return any(gates.names_person(person.name, s.quote) for s in person.sources)


def build(kept: list[Candidate], found: list[SourcingFoundPerson]) -> list[MeetPreviewPerson]:
    """People kept in earlier rounds, then this round's, each name once."""
    seen: set[str] = set()
    shown: list[MeetPreviewPerson] = []
    rows = [*kept, *(p for p in found if _named(p))]
    for person in rows:
        key = person.name.casefold()
        if key in seen:
            continue
        seen.add(key)
        source = person.sources[0].url if person.sources else None
        shown.append(
            MeetPreviewPerson(
                name=person.name,
                title=person.title,
                org=person.org,
                place=person.place,
                source_url=source,
            )
        )
    return shown


async def store(redis: Any, run_id: UUID, people: list[MeetPreviewPerson]) -> None:
    """The latest list replaces the last one. Never fails the run."""
    if redis is None or not people:
        return
    try:
        body = json.dumps([p.model_dump() for p in people])
        await redis.set(KEY.format(run_id), body, ex=TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001 - a preview, the run goes on
        logger.warning("meet people preview not stored: %s", type(exc).__name__)


async def read(redis: Any, run_id: UUID) -> list[MeetPreviewPerson]:
    """An empty list when Redis has nothing or cannot be read."""
    try:
        raw = await redis.get(KEY.format(run_id))
        if raw is None:
            return []
        rows = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
        return [MeetPreviewPerson.model_validate(r) for r in rows]
    except Exception as exc:  # noqa: BLE001 - the run reads without its preview
        logger.warning("meet people preview unreadable: %s", type(exc).__name__)
        return []
