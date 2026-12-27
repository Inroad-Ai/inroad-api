"""Someone who said not now: nobody writes to them until the user undoes it.
The refusal itself is in services/people_records.py, where every send and
draft passes."""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import outreach as outreach_db
from app.db import people as people_db
from app.models.person import Person

STOPPED = "You set them to not now, so this was not sent."


async def _update(db: AsyncSession, person: Person, values: dict[str, object]) -> Person:
    updated = await people_db.update_person(
        db, user_id=person.user_id, person_id=person.id, values=values, goal_id=person.goal_id
    )
    assert updated is not None  # the route read this person for this user
    return updated


async def pause(db: AsyncSession, *, person: Person, ask_again_on: date | None) -> Person:
    """Also takes back anything waiting to be sent to them."""
    await outreach_db.stop_waiting_sends(
        db, user_id=person.user_id, person_id=person.id, reason=STOPPED
    )
    values = {
        "not_now_since": person.not_now_since or datetime.now(UTC),
        "not_now_until": ask_again_on,
    }
    return await _update(db, person, values)


async def resume(db: AsyncSession, *, person: Person) -> Person:
    return await _update(db, person, {"not_now_since": None, "not_now_until": None})
