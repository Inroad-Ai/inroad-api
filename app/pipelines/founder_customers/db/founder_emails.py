"""The founder's sent emails. The one query across all users is the cron's
list of who may be written to; every other filters by user_id."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.goal import Goal
from app.models.user import User
from app.models.user_settings import UserSettings
from app.pipelines.founder_customers.models.founder_reminder import FounderSentEmail


@dataclass(frozen=True)
class Recipient:
    user_id: UUID
    goal_id: UUID
    email: str
    timezone: str


async def recipients(db: AsyncSession, *, user_id: UUID | None = None) -> list[Recipient]:
    """Each running founder goal of someone with a confirmed address."""
    query = (
        select(Goal.user_id, Goal.id, User.email, UserSettings.timezone)
        .join(User, User.id == Goal.user_id)
        .outerjoin(UserSettings, UserSettings.user_id == Goal.user_id)
        .where(
            Goal.journey == "founder",
            Goal.status == "active",
            User.email_verified_at.is_not(None),
            User.disabled_at.is_(None),
        )
        .order_by(Goal.user_id, Goal.id)
    )
    if user_id is not None:
        query = query.where(Goal.user_id == user_id)
    rows = await db.execute(query)
    return [Recipient(u, g, email, zone or "UTC") for u, g, email, zone in rows.all()]


async def claim(db: AsyncSession, *, user_id: UUID, goal_id: UUID, kind: str, key: str) -> bool:
    """False when this email was already sent."""
    result = await db.execute(
        insert(FounderSentEmail)
        .values(user_id=user_id, goal_id=goal_id, kind=kind, key=key)
        .on_conflict_do_nothing(constraint="founder_sent_emails_key")
        .returning(FounderSentEmail.id)
    )
    claimed = result.scalar_one_or_none() is not None
    await db.commit()
    return claimed


async def sent_keys(db: AsyncSession, *, user_id: UUID, goal_id: UUID, kind: str) -> set[str]:
    rows = await db.scalars(
        select(FounderSentEmail.key).where(
            FounderSentEmail.user_id == user_id,
            FounderSentEmail.goal_id == goal_id,
            FounderSentEmail.kind == kind,
        )
    )
    return set(rows.all())


async def count_since(db: AsyncSession, *, user_id: UUID, goal_id: UUID, since: datetime) -> int:
    count = await db.scalar(
        select(func.count())
        .select_from(FounderSentEmail)
        .where(
            FounderSentEmail.user_id == user_id,
            FounderSentEmail.goal_id == goal_id,
            FounderSentEmail.sent_at >= since,
        )
    )
    return int(count or 0)
