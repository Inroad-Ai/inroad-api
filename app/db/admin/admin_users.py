from __future__ import annotations

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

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


async def active_owner_count(db: AsyncSession) -> int:
    result = await db.execute(
        select(func.count())
        .select_from(AdminUser)
        .where(AdminUser.role == "owner", AdminUser.status == "active")
    )
    return int(result.scalar_one())
