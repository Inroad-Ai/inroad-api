"""Direct SQLAlchemy access to the users and refresh_tokens tables for the
new native auth stack."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.refresh_token import RefreshToken
from app.models.user import User


async def create_user(
    db: AsyncSession,
    *,
    email: str,
    hashed_password: str | None = None,
    google_sub: str | None = None,
    email_verified: bool = False,
) -> User:
    user = User(
        email=email,
        hashed_password=hashed_password,
        google_sub=google_sub,
        email_verified_at=datetime.now(UTC) if email_verified else None,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


async def get_user_by_id(db: AsyncSession, *, user_id: UUID) -> User | None:
    result = await db.execute(select(User).where(User.id == user_id))
    return result.scalar_one_or_none()


async def get_user_by_email(db: AsyncSession, *, email: str) -> User | None:
    result = await db.execute(select(User).where(User.email == email))
    return result.scalar_one_or_none()


async def list_users_by_email_affixes(db: AsyncSession, *, prefix: str, suffix: str) -> list[User]:
    result = await db.execute(
        select(User).where(
            User.email.startswith(prefix, autoescape=True),
            User.email.endswith(suffix, autoescape=True),
        )
    )
    return list(result.scalars())


async def delete_user(db: AsyncSession, *, user_id: UUID) -> None:
    """Their rows go with them: every table that holds user data cascades."""
    await db.execute(delete(User).where(User.id == user_id))
    await db.commit()


async def get_user_by_google_sub(db: AsyncSession, *, google_sub: str) -> User | None:
    result = await db.execute(select(User).where(User.google_sub == google_sub))
    return result.scalar_one_or_none()


async def set_google_sub(db: AsyncSession, *, user_id: UUID, google_sub: str) -> None:
    await db.execute(update(User).where(User.id == user_id).values(google_sub=google_sub))
    await db.commit()


async def mark_email_verified(db: AsyncSession, *, user_id: UUID) -> bool:
    """True the first time. A later call keeps the first date."""
    result = await db.execute(
        update(User)
        .where(User.id == user_id, User.email_verified_at.is_(None))
        .values(email_verified_at=datetime.now(UTC))
    )
    await db.commit()
    return result.rowcount > 0


async def set_password(db: AsyncSession, *, user_id: UUID, hashed_password: str | None) -> None:
    await db.execute(update(User).where(User.id == user_id).values(hashed_password=hashed_password))
    await db.commit()


async def revoke_all_refresh_tokens(db: AsyncSession, *, user_id: UUID) -> None:
    """Called on password reset: whoever prompted the reset may already hold
    a live session, and changing the password has to end it."""
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
    await db.commit()


async def create_refresh_token(
    db: AsyncSession, *, user_id: UUID, token_hash: str, expires_at: datetime
) -> RefreshToken:
    row = RefreshToken(user_id=user_id, token_hash=token_hash, expires_at=expires_at)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def get_refresh_token_by_hash(db: AsyncSession, *, token_hash: str) -> RefreshToken | None:
    result = await db.execute(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
    return result.scalar_one_or_none()


async def revoke_refresh_token(db: AsyncSession, *, token_hash: str) -> None:
    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.token_hash == token_hash)
        .values(revoked_at=datetime.now(UTC))
    )
    await db.commit()


async def users_signed_in_since(db: AsyncSession, *, since: datetime) -> set[UUID]:
    """Everyone issued a session since `since`, which a sign-in or a token
    refresh does: for system jobs deciding who is still using Introlee. A
    disabled account is never one of them."""
    rows = await db.scalars(
        select(RefreshToken.user_id)
        .join(User, User.id == RefreshToken.user_id)
        .where(RefreshToken.created_at >= since, User.disabled_at.is_(None))
        .distinct()
    )
    return set(rows)
