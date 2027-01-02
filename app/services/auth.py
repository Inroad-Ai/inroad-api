"""Business logic for the native auth stack: signup, email verification,
login, password reset, refresh, logout. Routers stay thin and call these."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.analytics import Event, capture
from app.core.errors import AppError
from app.core.security import (
    EMAIL_VERIFICATION_TTL,
    PASSWORD_RESET_TTL,
    REFRESH_TOKEN_TTL,
    create_access_token,
    generate_opaque_token,
    hash_opaque_token,
    hash_password,
    verify_password,
)
from app.db import auth_tokens as auth_tokens_db
from app.db import users as users_db
from app.models.auth_token import AuthToken
from app.models.user import User
from app.schemas.auth import TokenPair
from app.services import auth_email
from app.services.onboarding import drafts as onboarding_drafts

_EMAIL_VERIFICATION = "email_verification"
_PASSWORD_RESET = "password_reset"

_INVALID_CREDENTIALS = AppError(
    "invalid_credentials", "Incorrect email or password", status_code=401
)
_EMAIL_TAKEN = AppError("email_taken", "An account with this email already exists", status_code=409)
_INVALID_REFRESH_TOKEN = AppError(
    "invalid_refresh_token", "Refresh token is invalid or expired", status_code=401
)
_WRONG_CURRENT_PASSWORD = AppError(
    "invalid_current_password", "Your current password is not correct", status_code=400
)
_EMAIL_NOT_VERIFIED = AppError(
    "email_not_verified",
    "Confirm your email address before signing in. Check your inbox for the link.",
    status_code=403,
)
_ACCOUNT_DISABLED = AppError("account_disabled", "This account is disabled.", status_code=403)


def _require_active(user: User) -> None:
    if user.disabled_at is not None:
        raise _ACCOUNT_DISABLED


def _normalize_email(email: str) -> str:
    """Stored lowercase so "A@x.com" and "a@x.com" are one account, not two
    that shadow each other at login."""
    return email.strip().lower()


async def _issue_tokens(db: AsyncSession, *, user_id: UUID) -> TokenPair:
    refresh_token = generate_opaque_token()
    await users_db.create_refresh_token(
        db,
        user_id=user_id,
        token_hash=hash_opaque_token(refresh_token),
        expires_at=datetime.now(UTC) + REFRESH_TOKEN_TTL,
    )
    return TokenPair(
        access_token=create_access_token(user_id),
        refresh_token=refresh_token,
    )


async def _issue_email_token(
    db: AsyncSession, *, user_id: UUID, purpose: str, ttl: timedelta
) -> str:
    await auth_tokens_db.invalidate_outstanding(db, user_id=user_id, purpose=purpose)
    token = generate_opaque_token()
    await auth_tokens_db.create_token(
        db,
        user_id=user_id,
        purpose=purpose,
        token_hash=hash_opaque_token(token),
        expires_at=datetime.now(UTC) + ttl,
    )
    return token


async def _consume_email_token(
    db: AsyncSession, *, token: str, purpose: str, error: AppError
) -> AuthToken:
    row = await auth_tokens_db.get_token_by_hash(
        db, token_hash=hash_opaque_token(token), purpose=purpose
    )
    if row is None or row.used_at is not None or row.expires_at < datetime.now(UTC):
        raise error
    await auth_tokens_db.mark_used(db, token_id=row.id)
    return row


async def _confirm_email(db: AsyncSession, *, user_id: UUID, method: str) -> None:
    if await users_db.mark_email_verified(db, user_id=user_id):
        capture(Event.email_verified, user_id=user_id, method=method)


async def signup(db: AsyncSession, *, email: str, password: str) -> None:
    """Returns nothing on purpose: an account is not usable until its email
    is confirmed, so there is no session to hand back here."""
    normalized = _normalize_email(email)
    existing = await users_db.get_user_by_email(db, email=normalized)
    if existing is not None:
        raise _EMAIL_TAKEN

    try:
        user = await users_db.create_user(
            db, email=normalized, hashed_password=hash_password(password)
        )
    except IntegrityError as exc:
        # Backstop for a concurrent signup with the same email racing the
        # check above, not the primary path.
        await db.rollback()
        raise _EMAIL_TAKEN from exc
    capture(Event.signed_up, user_id=user.id, method="password")

    token = await _issue_email_token(
        db, user_id=user.id, purpose=_EMAIL_VERIFICATION, ttl=EMAIL_VERIFICATION_TTL
    )
    await auth_email.send_verification_email(to=user.email, token=token)


async def resend_verification(db: AsyncSession, *, email: str) -> None:
    """Silent on an unknown or already-verified address: the response is the
    same either way, so this can't be used to test whether an account
    exists."""
    user = await users_db.get_user_by_email(db, email=_normalize_email(email))
    if user is None or user.email_verified_at is not None or user.disabled_at is not None:
        return

    token = await _issue_email_token(
        db, user_id=user.id, purpose=_EMAIL_VERIFICATION, ttl=EMAIL_VERIFICATION_TTL
    )
    await auth_email.send_verification_email(to=user.email, token=token)


async def verify_email(db: AsyncSession, *, token: str) -> TokenPair:
    """Signs the user in on success: they just proved they own the inbox,
    and bouncing them to a login form to retype a password they set two
    minutes ago is friction with no security value."""
    row = await _consume_email_token(
        db,
        token=token,
        purpose=_EMAIL_VERIFICATION,
        error=AppError(
            "invalid_verification_token",
            "This confirmation link is invalid or has expired. Request a new one.",
            status_code=400,
        ),
    )
    user = await users_db.get_user_by_id(db, user_id=row.user_id)
    if user is None:
        raise _INVALID_REFRESH_TOKEN
    _require_active(user)
    await _confirm_email(db, user_id=row.user_id, method="password")
    tokens = await _issue_tokens(db, user_id=row.user_id)
    await onboarding_drafts.start_lookup(db, user_id=row.user_id)
    return tokens


async def login(db: AsyncSession, *, email: str, password: str) -> TokenPair:
    user = await users_db.get_user_by_email(db, email=_normalize_email(email))
    # A Google-only account has no password hash; there is nothing to check
    # against, and saying so would confirm the address is registered.
    if user is None or user.hashed_password is None:
        raise _INVALID_CREDENTIALS
    if not verify_password(password, user.hashed_password):
        raise _INVALID_CREDENTIALS
    # After the password: saying it sooner would confirm the address is registered.
    _require_active(user)
    if user.email_verified_at is None:
        raise _EMAIL_NOT_VERIFIED

    tokens = await _issue_tokens(db, user_id=user.id)
    capture(Event.logged_in, user_id=user.id, method="password")
    return tokens


async def forgot_password(db: AsyncSession, *, email: str) -> None:
    """Always succeeds from the caller's point of view, whether or not the
    address is registered. The response is the enumeration surface here, not
    the email."""
    user = await users_db.get_user_by_email(db, email=_normalize_email(email))
    if user is None:
        return

    token = await _issue_email_token(
        db, user_id=user.id, purpose=_PASSWORD_RESET, ttl=PASSWORD_RESET_TTL
    )
    await auth_email.send_password_reset_email(to=user.email, token=token)


async def reset_password(db: AsyncSession, *, token: str, password: str) -> TokenPair:
    """Signs the user in afterward, for the same reason verify_email does:
    reaching the link proved they own the inbox."""
    row = await _consume_email_token(
        db,
        token=token,
        purpose=_PASSWORD_RESET,
        error=AppError(
            "invalid_reset_token",
            "This reset link is invalid or has expired. Request a new one.",
            status_code=400,
        ),
    )
    user = await users_db.get_user_by_id(db, user_id=row.user_id)
    if user is None:
        raise _INVALID_REFRESH_TOKEN
    _require_active(user)
    await users_db.set_password(db, user_id=row.user_id, hashed_password=hash_password(password))
    # Reaching the link proves control of the inbox, which is the same thing
    # verification checks - an unverified account shouldn't stay locked out
    # after proving it twice.
    await _confirm_email(db, user_id=row.user_id, method="password")
    # Revoked before the new pair is issued, so the session handed back here
    # isn't caught by the sweep it triggers.
    await users_db.revoke_all_refresh_tokens(db, user_id=row.user_id)
    return await _issue_tokens(db, user_id=row.user_id)


async def change_password(
    db: AsyncSession, *, user_id: UUID, current_password: str | None, new_password: str
) -> TokenPair:
    """Sets the first password of a Google-only account, or replaces one after
    checking the current one. Every other session is signed out, as on a
    reset; the caller gets a fresh pair."""
    user = await get_user(db, user_id=user_id)
    _require_active(user)
    if user.hashed_password is not None and not (
        current_password and verify_password(current_password, user.hashed_password)
    ):
        raise _WRONG_CURRENT_PASSWORD
    await users_db.set_password(db, user_id=user_id, hashed_password=hash_password(new_password))
    await users_db.revoke_all_refresh_tokens(db, user_id=user_id)
    return await _issue_tokens(db, user_id=user_id)


async def sign_in_with_google(
    db: AsyncSession, *, google_sub: str, email: str, name: str | None = None
) -> TokenPair:
    """Links to an existing account by email rather than creating a second
    one: someone who signed up with a password and later clicks "continue
    with Google" means the same person, and Google has already verified the
    address.

    That only holds once the address was confirmed. Before that, anyone could
    have registered it, so the password and sessions on the account are
    discarded rather than handed to the Google user's account."""
    normalized = _normalize_email(email)

    user = await users_db.get_user_by_google_sub(db, google_sub=google_sub)
    if user is None:
        user = await users_db.get_user_by_email(db, email=normalized)
        if user is not None:
            _require_active(user)
            await users_db.set_google_sub(db, user_id=user.id, google_sub=google_sub)
        else:
            user = await users_db.create_user(
                db, email=normalized, google_sub=google_sub, email_verified=True
            )
            capture(Event.signed_up, user_id=user.id, method="google")
            capture(Event.email_verified, user_id=user.id, method="google")

    _require_active(user)
    if user.email_verified_at is None:
        # Cleared before the address is marked confirmed: a failure in between
        # must not leave a confirmed account with the old password.
        await users_db.set_password(db, user_id=user.id, hashed_password=None)
        await users_db.revoke_all_refresh_tokens(db, user_id=user.id)
        await _confirm_email(db, user_id=user.id, method="google")

    tokens = await _issue_tokens(db, user_id=user.id)
    capture(Event.logged_in, user_id=user.id, method="google")
    await onboarding_drafts.start_lookup(db, user_id=user.id, google_name=name)
    return tokens


async def get_user(db: AsyncSession, *, user_id: UUID) -> User:
    """Missing row means the account was deleted while a valid token was in
    flight. That's a 401, not a 404: the token identifies nobody now."""
    user = await users_db.get_user_by_id(db, user_id=user_id)
    if user is None:
        raise AppError("invalid_token", "Account no longer exists", status_code=401)
    return user


async def refresh(db: AsyncSession, *, refresh_token: str) -> str:
    row = await users_db.get_refresh_token_by_hash(db, token_hash=hash_opaque_token(refresh_token))
    if row is None or row.revoked_at is not None or row.expires_at < datetime.now(UTC):
        raise _INVALID_REFRESH_TOKEN
    user = await users_db.get_user_by_id(db, user_id=row.user_id)
    if user is None:
        raise _INVALID_REFRESH_TOKEN
    _require_active(user)

    return create_access_token(row.user_id)


async def logout(db: AsyncSession, *, refresh_token: str) -> None:
    """Revokes the refresh token so it can't be used again before its
    natural expiry. A no-op on an already-invalid token: logout isn't the
    place to reveal whether a token was ever valid."""
    await users_db.revoke_refresh_token(db, token_hash=hash_opaque_token(refresh_token))
