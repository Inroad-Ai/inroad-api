from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin_session import AdminSession
from app.models.admin_user import AdminUser


async def get_by_id(db: AsyncSession, *, admin_user_id: UUID) -> AdminUser | None:
    result = await db.execute(select(AdminUser).where(AdminUser.id == admin_user_id))
    return result.scalar_one_or_none()


async def get_by_email(db: AsyncSession, *, email: str) -> AdminUser | None:
    result = await db.execute(select(AdminUser).where(AdminUser.email == email))
    return result.scalar_one_or_none()


async def create_owner(db: AsyncSession, *, email: str, name: str) -> AdminUser:
    row = AdminUser(email=email, name=name, role="owner", status="active")
    db.add(row)
    await db.flush()
    return row


async def create(
    db: AsyncSession, *, email: str, name: str, role: str, created_by: UUID
) -> AdminUser:
    row = AdminUser(email=email, name=name, role=role, status="active", created_by=created_by)
    db.add(row)
    await db.flush()
    return row


async def active_owner_count(db: AsyncSession) -> int:
    result = await db.execute(
        select(func.count())
        .select_from(AdminUser)
        .where(AdminUser.role == "owner", AdminUser.status == "active")
    )
    return int(result.scalar_one())


async def list_page(
    db: AsyncSession, *, before: tuple[datetime, UUID] | None, limit: int
) -> list[AdminUser]:
    statement = select(AdminUser).order_by(AdminUser.created_at.desc(), AdminUser.id.desc())
    if before:
        statement = statement.where(tuple_(AdminUser.created_at, AdminUser.id) < tuple_(*before))
    return list((await db.scalars(statement.limit(limit + 1))).all())


async def lock_all(db: AsyncSession) -> list[AdminUser]:
    return list(
        (await db.scalars(select(AdminUser).order_by(AdminUser.id).with_for_update())).all()
    )


async def revoke_sessions(db: AsyncSession, *, admin_user_id: UUID) -> None:
    await db.execute(
        update(AdminSession)
        .where(AdminSession.admin_user_id == admin_user_id, AdminSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
