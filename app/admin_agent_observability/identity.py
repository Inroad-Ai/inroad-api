"""Who the person is, sent to inroad-agents only so it can hide their name and
email in its observability records. Agents take it out of the context before
any agent or prompt sees it."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.profile import Profile
from app.models.user import User


class UserIdentity(BaseModel):
    name: str | None = None
    email: str | None = None


async def user_identity(db: AsyncSession, *, user_id: UUID) -> UserIdentity:
    """Name from the profile, email from the account."""
    row = (
        await db.execute(
            select(User.email, Profile.first_name, Profile.last_name)
            .outerjoin(Profile, Profile.user_id == User.id)
            .where(User.id == user_id)
        )
    ).first()
    if row is None:
        return UserIdentity()
    email, first, last = row
    name = " ".join(part for part in (first, last) if part) or None
    return UserIdentity(name=name, email=email)
