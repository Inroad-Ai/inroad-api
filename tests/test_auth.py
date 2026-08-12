"""Tests for the native (non-Supabase) auth stack: signup, login, refresh,
logout. Runs against a real Postgres test database (see conftest.py's
db_session fixture), each test in its own rolled-back transaction.

Exercises app.services.auth directly rather than through HTTP: this stack
talks to Postgres through SQLAlchemy, not through the PostgREST/httpx
boundary the rest of the suite mocks, so there's no HTTP layer to test
against here, and (see conftest.py) routing an async session through
httpx's ASGI transport hits real asyncpg cross-task issues. The four
endpoints themselves were exercised end to end with curl, see the phase 2
report.
"""

from __future__ import annotations

import pytest

from app.core.errors import AppError
from app.services import auth as auth_service


async def test_signup_success(db_session):
    tokens = await auth_service.signup(
        db_session, email="new@example.com", password="correcthorsebattery"
    )

    assert tokens.token_type == "bearer"
    assert tokens.access_token
    assert tokens.refresh_token


async def test_signup_duplicate_email(db_session):
    await auth_service.signup(
        db_session, email="dupe@example.com", password="correcthorsebattery"
    )

    with pytest.raises(AppError) as exc_info:
        await auth_service.signup(
            db_session, email="dupe@example.com", password="anotherpassword"
        )

    assert exc_info.value.code == "email_taken"
    assert exc_info.value.status_code == 409


async def test_login_success(db_session):
    await auth_service.signup(
        db_session, email="login@example.com", password="correcthorsebattery"
    )

    tokens = await auth_service.login(
        db_session, email="login@example.com", password="correcthorsebattery"
    )

    assert tokens.access_token
    assert tokens.refresh_token


async def test_login_wrong_password(db_session):
    await auth_service.signup(
        db_session, email="wrongpw@example.com", password="correcthorsebattery"
    )

    with pytest.raises(AppError) as exc_info:
        await auth_service.login(
            db_session, email="wrongpw@example.com", password="not-the-password"
        )

    assert exc_info.value.code == "invalid_credentials"
    assert exc_info.value.status_code == 401


async def test_login_nonexistent_user(db_session):
    with pytest.raises(AppError) as exc_info:
        await auth_service.login(
            db_session, email="ghost@example.com", password="whateveryoulike"
        )

    assert exc_info.value.code == "invalid_credentials"
    assert exc_info.value.status_code == 401


async def test_refresh_success(db_session):
    tokens = await auth_service.signup(
        db_session, email="refresh@example.com", password="correcthorsebattery"
    )

    new_access_token = await auth_service.refresh(
        db_session, refresh_token=tokens.refresh_token
    )

    # Not asserting it differs from the original access token: minted in
    # the same second, the two JWTs carry identical iat/exp claims and are
    # byte-identical, that's expected, not a bug.
    assert new_access_token


async def test_refresh_invalid_token(db_session):
    with pytest.raises(AppError) as exc_info:
        await auth_service.refresh(db_session, refresh_token="not-a-real-token")

    assert exc_info.value.code == "invalid_refresh_token"
    assert exc_info.value.status_code == 401


async def test_refresh_after_logout_fails(db_session):
    tokens = await auth_service.signup(
        db_session, email="logout@example.com", password="correcthorsebattery"
    )

    await auth_service.logout(db_session, refresh_token=tokens.refresh_token)

    with pytest.raises(AppError) as exc_info:
        await auth_service.refresh(db_session, refresh_token=tokens.refresh_token)

    assert exc_info.value.code == "invalid_refresh_token"


async def test_logout_on_unknown_token_is_a_no_op(db_session):
    """Doesn't raise: logout isn't the place to reveal whether a token was
    ever valid."""
    await auth_service.logout(db_session, refresh_token="never-issued")
