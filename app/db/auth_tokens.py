"""Direct access to the auth_tokens table (email verification, password reset).

Lookups are by token_hash rather than user_id because the token is what
identifies the user at that point - nobody is signed in when a reset link is
clicked. The hash is unique and high-entropy, and the row carries the user_id
that every downstream query then scopes by, the same shape as refresh_tokens.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth_token import AuthToken


async def create_token(
    db: AsyncSession,
    *,
    user_id: UUID,
    purpose: str,
    token_hash: str,
    expires_at: datetime,
) -> AuthToken:
    row = AuthToken(
        user_id=user_id, purpose=purpose, token_hash=token_hash, expires_at=expires_at
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def get_token_by_hash(
    db: AsyncSession, *, token_hash: str, purpose: str
) -> Optional[AuthToken]:
    result = await db.execute(
        select(AuthToken).where(
            AuthToken.token_hash == token_hash, AuthToken.purpose == purpose
        )
    )
    return result.scalar_one_or_none()


async def mark_used(db: AsyncSession, *, token_id: UUID) -> None:
    await db.execute(
        update(AuthToken)
        .where(AuthToken.id == token_id)
        .values(used_at=datetime.now(timezone.utc))
    )
    await db.commit()


async def invalidate_outstanding(db: AsyncSession, *, user_id: UUID, purpose: str) -> None:
    """Issuing a new link burns the previous ones, so a forwarded or leaked
    older email stops working the moment a fresh one is requested."""
    await db.execute(
        update(AuthToken)
        .where(
            AuthToken.user_id == user_id,
            AuthToken.purpose == purpose,
            AuthToken.used_at.is_(None),
        )
        .values(used_at=datetime.now(timezone.utc))
    )
    await db.commit()
