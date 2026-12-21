"""Approving a day's drafts in one go. Each email is scheduled through the
same call a single schedule uses, so every refusal that applies to one send
applies here; the ones refused are reported, not hidden. A refusal is raised
before anything is written, so one person's refusal never undoes another's. Sends are spread out
so they do not leave in a burst."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.settings import settings
from app.schemas.outreach import BatchApproveOut, BatchSkipped, BatchSlot
from app.services import outreach_scheduling

_FIRST_SLOT_AFTER = timedelta(minutes=3)
# Added to the send guard's minimum gap so the gaps are not all the same.
_EXTRA_GAP_MINUTES = (3, 9)


def spread(start: datetime, count: int, *, rng: random.Random) -> list[datetime]:
    """`count` times from `start`, each at least the send guard's gap after the
    one before, with a few minutes of variation."""
    slots, at = [], start
    for _ in range(count):
        slots.append(at)
        at += timedelta(
            seconds=settings.send_min_gap_seconds + rng.randint(*_EXTRA_GAP_MINUTES) * 60
        )
    return slots


async def approve_batch(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_ids: list[UUID],
    sequence_index: int,
    start_at: datetime | None,
    rng: random.Random | None = None,
) -> BatchApproveOut:
    now = datetime.now(UTC)
    earliest = now + _FIRST_SLOT_AFTER
    start = max(start_at.astimezone(UTC) if start_at else earliest, earliest)
    unique = list(dict.fromkeys(person_ids))
    slots = spread(start, len(unique), rng=rng or random.Random())
    scheduled: list[BatchSlot] = []
    skipped: list[BatchSkipped] = []
    for person_id, slot in zip(unique, slots, strict=True):
        try:
            draft = await outreach_scheduling.schedule(
                db,
                user_id=user_id,
                goal_id=goal_id,
                person_id=person_id,
                sequence_index=sequence_index,
                send_at=slot,
            )
        except AppError as exc:
            skipped.append(BatchSkipped(person_id=person_id, code=exc.code, message=exc.message))
            continue
        scheduled.append(BatchSlot(person_id=person_id, send_at=draft.scheduled_for or slot))
    return BatchApproveOut(scheduled=scheduled, skipped=skipped)
