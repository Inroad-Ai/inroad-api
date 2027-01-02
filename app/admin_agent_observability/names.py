"""Names and emails for people in the agent record. The record is kept in LangSmith, which
is never sent them, so they are added here from the person's own account."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile import Profile
from app.models.user import User


class Named(Protocol):
    user_name: str | None
    user_email: str | None


async def add_names(db: AsyncSession, rows: Sequence[Named]) -> None:
    """Fills user_name and user_email in place. A deleted account stays without either."""
    ids: set[UUID] = {i for row in rows if (i := getattr(row, "user_id", None))}
    if not ids:
        return
    found = await db.execute(
        select(User.id, User.email, Profile.first_name, Profile.last_name)
        .outerjoin(Profile, Profile.user_id == User.id)
        .where(User.id.in_(ids))
    )
    known = {
        user_id: (" ".join(p for p in (first, last) if p) or None, email)
        for user_id, email, first, last in found
    }
    for row in rows:
        row.user_name, row.user_email = known.get(getattr(row, "user_id", None), (None, None))


def matches(row: Named, search: str) -> bool:
    text = search.casefold()
    return any(text in (value or "").casefold() for value in (row.user_name, row.user_email))
