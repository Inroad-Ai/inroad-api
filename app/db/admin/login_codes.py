from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin_login_code import AdminLoginCode


async def create(
    db: AsyncSession, *, admin_user_id: UUID, code_hash: str, expires_at: datetime
) -> AdminLoginCode:
    row = AdminLoginCode(
        admin_user_id=admin_user_id,
        code_hash=code_hash,
        expires_at=expires_at,
    )
    db.add(row)
    await db.flush()
    return row


async def consume(db: AsyncSession, *, code_hash: str) -> AdminLoginCode | None:
    """Atomically mark one unexpired, unused code as consumed.

    A single UPDATE is necessary: a SELECT then ORM mutation permits two
    concurrent callback requests to both observe ``used_at IS NULL``.
    """
    result = await db.execute(
        update(AdminLoginCode)
        .where(
            AdminLoginCode.code_hash == code_hash,
            AdminLoginCode.used_at.is_(None),
            AdminLoginCode.expires_at > func.now(),
        )
        .values(used_at=func.now())
        .returning(AdminLoginCode)
    )
    return result.scalar_one_or_none()
