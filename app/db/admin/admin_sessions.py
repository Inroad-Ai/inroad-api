from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin_session import AdminSession


async def create(
    db: AsyncSession,
    *,
    admin_user_id: UUID,
    expires_at: datetime,
    user_agent: str,
    session_id: UUID | None = None,
) -> AdminSession:
    row = AdminSession(
        id=session_id,
        admin_user_id=admin_user_id,
        expires_at=expires_at,
        user_agent=user_agent[:300],
    )
    db.add(row)
    await db.flush()
    return row


async def get_by_id(db: AsyncSession, *, session_id: UUID) -> AdminSession | None:
    result = await db.execute(select(AdminSession).where(AdminSession.id == session_id))
    return result.scalar_one_or_none()


async def revoke(db: AsyncSession, *, session: AdminSession) -> None:
    if session.revoked_at is None:
        session.revoked_at = datetime.now(UTC)
        await db.flush()
