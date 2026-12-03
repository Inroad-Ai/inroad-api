"""Cross-user queries used only by the feature-flagged admin API."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Select, delete, func, or_, select, union_all, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.company import Company
from app.models.connection import Connection
from app.models.llm_assignment import LLMAssignment
from app.models.notification import Notification
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.profile import Profile
from app.models.refresh_token import RefreshToken
from app.models.research_run import ResearchRun
from app.models.user import User

# Every user-owned table the admin record pages through or counts.
_UserOwned = (
    type[Company]
    | type[Person]
    | type[OutreachDraft]
    | type[PipelineRun]
    | type[ResearchRun]
    | type[Connection]
    | type[LLMAssignment]
    | type[Notification]
)


async def list_users_page(
    db: AsyncSession,
    *,
    query: str | None,
    status: str | None,
    created_from: datetime | None,
    created_to: datetime | None,
    before: tuple[datetime, UUID] | None,
    limit: int,
) -> list[User]:
    statement = select(User)
    if query:
        # ILIKE treats percent and underscore as wildcards. Escape them so a
        # support search is always a literal email prefix lookup.
        escaped = query.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        statement = statement.where(User.email.ilike(f"{escaped}%", escape="\\"))
    if status == "unverified":
        statement = statement.where(User.email_verified_at.is_(None))
    if status == "active":
        statement = statement.where(User.email_verified_at.is_not(None), User.disabled_at.is_(None))
    if status == "disabled":
        statement = statement.where(User.disabled_at.is_not(None))
    if created_from:
        statement = statement.where(User.created_at >= created_from)
    if created_to:
        statement = statement.where(User.created_at <= created_to)
    if before:
        statement = statement.where(
            or_(User.created_at < before[0], (User.created_at == before[0]) & (User.id < before[1]))
        )
    statement = statement.order_by(User.created_at.desc(), User.id.desc()).limit(limit + 1)
    return list((await db.scalars(statement)).all())


async def get_user(db: AsyncSession, *, user_id: UUID) -> User | None:
    return await db.scalar(select(User).where(User.id == user_id))


async def get_profile(db: AsyncSession, *, user_id: UUID) -> Profile | None:
    return await db.scalar(select(Profile).where(Profile.user_id == user_id))


async def user_counts(db: AsyncSession, *, user_id: UUID) -> tuple[int, int, int, int]:
    async def count(model: _UserOwned) -> int:
        statement = select(func.count()).select_from(model).where(model.user_id == user_id)
        return int(await db.scalar(statement) or 0)

    return (
        await count(Company),
        await count(Person),
        await count(OutreachDraft),
        await count(PipelineRun) + await count(ResearchRun),
    )


async def last_user_activity_at(db: AsyncSession, *, user_id: UUID) -> datetime | None:
    """Return the latest persisted update to data owned by one user.

    This intentionally excludes notifications and research output: those can
    be produced by background work without an action from the account owner.
    """
    activity = union_all(
        select(User.updated_at.label("occurred_at")).where(User.id == user_id),
        select(Profile.updated_at.label("occurred_at")).where(Profile.user_id == user_id),
        select(Company.updated_at.label("occurred_at")).where(Company.user_id == user_id),
        select(Person.updated_at.label("occurred_at")).where(Person.user_id == user_id),
        select(OutreachDraft.updated_at.label("occurred_at")).where(
            OutreachDraft.user_id == user_id
        ),
        select(Connection.updated_at.label("occurred_at")).where(Connection.user_id == user_id),
        select(LLMAssignment.updated_at.label("occurred_at")).where(
            LLMAssignment.user_id == user_id
        ),
    ).subquery("admin_user_activity")
    return await db.scalar(select(func.max(activity.c.occurred_at)))


def _page_after(
    statement: Select[Any], model: _UserOwned, before: tuple[datetime, UUID] | None, limit: int
) -> Select[Any]:
    """Apply the standard stable admin keyset contract to a child collection."""
    if before:
        statement = statement.where(
            or_(
                model.created_at < before[0],
                (model.created_at == before[0]) & (model.id < before[1]),
            )
        )
    return statement.order_by(model.created_at.desc(), model.id.desc()).limit(limit + 1)


async def list_companies(
    db: AsyncSession, *, user_id: UUID, before: tuple[datetime, UUID] | None, limit: int
) -> list[tuple[Company, bool | None]]:
    # A correlated scalar subquery keeps the company page to one database
    # round-trip. `None` means the company has never had research; otherwise
    # the boolean is the latest run's partial flag.
    latest_partial = (
        select(ResearchRun.partial)
        .where(ResearchRun.company_id == Company.id)
        .order_by(ResearchRun.created_at.desc(), ResearchRun.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    statement = select(Company, latest_partial.label("research_partial")).where(
        Company.user_id == user_id
    )
    if before:
        statement = statement.where(
            or_(
                Company.created_at < before[0],
                (Company.created_at == before[0]) & (Company.id < before[1]),
            )
        )
    statement = statement.order_by(Company.created_at.desc(), Company.id.desc()).limit(limit + 1)
    return [(company, partial) for company, partial in (await db.execute(statement)).all()]


async def list_people(
    db: AsyncSession, *, user_id: UUID, before: tuple[datetime, UUID] | None, limit: int
) -> list[Person]:
    statement = _page_after(select(Person).where(Person.user_id == user_id), Person, before, limit)
    return list((await db.scalars(statement)).all())


async def list_outreach(
    db: AsyncSession, *, user_id: UUID, before: tuple[datetime, UUID] | None, limit: int
) -> list[OutreachDraft]:
    statement = _page_after(
        select(OutreachDraft).where(OutreachDraft.user_id == user_id), OutreachDraft, before, limit
    )
    return list((await db.scalars(statement)).all())


async def get_outreach(db: AsyncSession, *, user_id: UUID, draft_id: UUID) -> OutreachDraft | None:
    return await db.scalar(
        select(OutreachDraft).where(OutreachDraft.user_id == user_id, OutreachDraft.id == draft_id)
    )


async def list_connections(
    db: AsyncSession, *, user_id: UUID, before: tuple[datetime, UUID] | None, limit: int
) -> list[Connection]:
    statement = _page_after(
        select(Connection).where(Connection.user_id == user_id), Connection, before, limit
    )
    return list((await db.scalars(statement)).all())


async def list_llm_assignments(
    db: AsyncSession, *, user_id: UUID, before: tuple[datetime, UUID] | None, limit: int
) -> list[LLMAssignment]:
    statement = _page_after(
        select(LLMAssignment).where(LLMAssignment.user_id == user_id), LLMAssignment, before, limit
    )
    return list((await db.scalars(statement)).all())


async def list_notifications(
    db: AsyncSession, *, user_id: UUID, before: tuple[datetime, UUID] | None, limit: int
) -> list[Notification]:
    statement = _page_after(
        select(Notification).where(Notification.user_id == user_id), Notification, before, limit
    )
    return list((await db.scalars(statement)).all())


async def revoke_refresh_tokens(db: AsyncSession, *, user_id: UUID, at: datetime) -> int:
    """Unlike app.db.users, leaves the commit to the caller: the revocation
    and its audit record share one transaction."""
    result = await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=at)
    )
    return int(result.rowcount or 0)


async def set_disabled_at(db: AsyncSession, *, user_id: UUID, at: datetime | None) -> None:
    await db.execute(update(User).where(User.id == user_id).values(disabled_at=at))


async def delete_user(db: AsyncSession, *, user_id: UUID) -> None:
    await db.execute(delete(User).where(User.id == user_id))
