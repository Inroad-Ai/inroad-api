"""Business logic for the native (non-Supabase) auth stack: signup, login,
refresh, logout. Routers stay thin and just call these."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.security import (
    REFRESH_TOKEN_TTL,
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from app.db import users as users_db
from app.models.user import User
from app.schemas.auth import TokenPair

_INVALID_CREDENTIALS = AppError(
    "invalid_credentials", "Incorrect email or password", status_code=401
)
_EMAIL_TAKEN = AppError(
    "email_taken", "An account with this email already exists", status_code=409
)
_INVALID_REFRESH_TOKEN = AppError(
    "invalid_refresh_token", "Refresh token is invalid or expired", status_code=401
)


async def _issue_tokens(db: AsyncSession, *, user_id: UUID) -> TokenPair:
    refresh_token = generate_refresh_token()
    await users_db.create_refresh_token(
        db,
        user_id=user_id,
        token_hash=hash_refresh_token(refresh_token),
        expires_at=datetime.now(timezone.utc) + REFRESH_TOKEN_TTL,
    )
    return TokenPair(
        access_token=create_access_token(user_id),
        refresh_token=refresh_token,
    )


async def signup(db: AsyncSession, *, email: str, password: str) -> TokenPair:
    existing = await users_db.get_user_by_email(db, email=email)
    if existing is not None:
        raise _EMAIL_TAKEN

    try:
        user = await users_db.create_user(
            db, email=email, hashed_password=hash_password(password)
        )
    except IntegrityError as exc:
        # Backstop for a concurrent signup with the same email racing the
        # check above, not the primary path.
        await db.rollback()
        raise _EMAIL_TAKEN from exc

    return await _issue_tokens(db, user_id=user.id)


async def login(db: AsyncSession, *, email: str, password: str) -> TokenPair:
    user = await users_db.get_user_by_email(db, email=email)
    if user is None or not verify_password(password, user.hashed_password):
        raise _INVALID_CREDENTIALS

    return await _issue_tokens(db, user_id=user.id)


async def get_user(db: AsyncSession, *, user_id: UUID) -> User:
    """Missing row means the account was deleted while a valid token was in
    flight. That's a 401, not a 404: the token identifies nobody now."""
    user = await users_db.get_user_by_id(db, user_id=user_id)
    if user is None:
        raise AppError("invalid_token", "Account no longer exists", status_code=401)
    return user


async def refresh(db: AsyncSession, *, refresh_token: str) -> str:
    row = await users_db.get_refresh_token_by_hash(
        db, token_hash=hash_refresh_token(refresh_token)
    )
    if (
        row is None
        or row.revoked_at is not None
        or row.expires_at < datetime.now(timezone.utc)
    ):
        raise _INVALID_REFRESH_TOKEN

    return create_access_token(row.user_id)


async def logout(db: AsyncSession, *, refresh_token: str) -> None:
    """Revokes the refresh token so it can't be used again before its
    natural expiry. A no-op on an already-invalid token: logout isn't the
    place to reveal whether a token was ever valid."""
    await users_db.revoke_refresh_token(db, token_hash=hash_refresh_token(refresh_token))
