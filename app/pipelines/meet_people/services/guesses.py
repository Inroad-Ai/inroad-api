"""Guesses counted from whom the user wrote to, never written by a model. Only
a shared reason or a place, by name of the kind: no free text from a page, so
nothing private about anyone can end up in one."""

from __future__ import annotations

import re
from collections import Counter
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import settings as settings_db
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.db import meetings as meetings_db

FROM_PEOPLE = 4
_SHARED = {
    "same_place": "are in the same place as you",
    "same_school": "went to the same school as you",
    "same_work": "share past work with you",
    "same_problem": "work on the same problem as you",
}
WRITTEN_TO = "Counted from the people you wrote to"


def _slug(text: str) -> str:
    return re.sub(r"[^\w]+", "-", text.casefold()).strip("-")


async def counted(db: AsyncSession, *, user_id: UUID) -> dict[str, str]:
    """Guess id to its sentence, for those that hold for enough people."""
    people = await meet_db.meet_persons(db, user_id=user_id)
    sent = await meetings_db.first_sends(db, user_id=user_id, person_ids=[p.id for p in people])
    written = [
        p for p in people if p.contacted_at or p.stage in ("contacted", "replied") or p.id in sent
    ]
    shared = Counter(
        kind
        for p in written
        for kind in {c.get("kind") for c in p.common_ground or []}
        if kind in _SHARED
    )
    places = Counter(p.location.strip() for p in written if p.location and p.location.strip())
    found = {
        f"shared:{kind}": f"{count} of the people you wrote to {_SHARED[kind]}."
        for kind, count in shared.most_common()
        if count >= FROM_PEOPLE
    }
    found |= {
        f"place:{_slug(place)}": f"{count} of the people you wrote to are in {place}."
        for place, count in places.most_common()
        if count >= FROM_PEOPLE and _slug(place)
    }
    return found


async def answers(db: AsyncSession, *, user_id: UUID) -> dict[str, dict]:
    """Guess id to {"answer": "true" | "wrong", "text": ..., "date": ...}."""
    row = await settings_db.get_settings_by_user_id(db, user_id=user_id)
    return dict(row.guess_answers or {}) if row else {}


async def keep(db: AsyncSession, *, user_id: UUID, stored: dict[str, dict]) -> None:
    await settings_db.upsert_settings(db, user_id=user_id, values={"guess_answers": stored})
