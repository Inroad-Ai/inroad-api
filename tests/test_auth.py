"""Tests for the auth stack: signup and email confirmation, login, password
reset, Google sign-in, refresh, logout. Runs against a real Postgres test
database (see conftest.py's db_session fixture), each test in its own
rolled-back transaction.

Exercises app.services.auth directly rather than through HTTP: this stack
talks to Postgres through SQLAlchemy, not through an httpx boundary the
suite can mock, and (see conftest.py) routing an async session through
httpx's ASGI transport hits real asyncpg cross-task issues.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.core.errors import AppError
from app.core.security import decode_access_token, hash_opaque_token
from app.db import users as users_db
from app.services import auth as auth_service
from tests.helpers import TEST_PASSWORD, make_user, token_from_email


async def _signup_and_confirm(db_session, sent_emails, email: str):
    await auth_service.signup(db_session, email=email, password=TEST_PASSWORD)
    return await auth_service.verify_email(
        db_session, token=token_from_email(sent_emails[-1]["body"])
    )


# --- signup and email confirmation ---


async def test_signup_sends_a_confirmation_email(db_session, sent_emails):
    await auth_service.signup(db_session, email="new@example.com", password=TEST_PASSWORD)

    assert len(sent_emails) == 1
    assert sent_emails[0]["to"] == "new@example.com"
    assert "/verify-email?token=" in sent_emails[0]["body"]


async def test_signup_leaves_the_account_unverified(db_session, sent_emails):
    await auth_service.signup(db_session, email="pending@example.com", password=TEST_PASSWORD)

    user = await users_db.get_user_by_email(db_session, email="pending@example.com")
    assert user.email_verified_at is None


async def test_signup_duplicate_email(db_session):
    await auth_service.signup(db_session, email="dupe@example.com", password=TEST_PASSWORD)

    with pytest.raises(AppError) as exc_info:
        await auth_service.signup(db_session, email="dupe@example.com", password="anotherpassword")

    assert exc_info.value.code == "email_taken"
    assert exc_info.value.status_code == 409


async def test_email_is_stored_lowercase(db_session, sent_emails):
    await auth_service.signup(db_session, email="MixedCase@Example.com", password=TEST_PASSWORD)

    assert await users_db.get_user_by_email(db_session, email="mixedcase@example.com")


async def test_verify_email_marks_verified_and_signs_in(db_session, sent_emails):
    tokens = await _signup_and_confirm(db_session, sent_emails, "confirm@example.com")

    assert tokens.access_token
    assert tokens.refresh_token
    user = await users_db.get_user_by_email(db_session, email="confirm@example.com")
    assert user.email_verified_at is not None


async def test_verification_token_is_single_use(db_session, sent_emails):
    await auth_service.signup(db_session, email="once@example.com", password=TEST_PASSWORD)
    token = token_from_email(sent_emails[-1]["body"])
    await auth_service.verify_email(db_session, token=token)

    with pytest.raises(AppError) as exc_info:
        await auth_service.verify_email(db_session, token=token)

    assert exc_info.value.code == "invalid_verification_token"


async def test_verify_email_rejects_an_unknown_token(db_session):
    with pytest.raises(AppError) as exc_info:
        await auth_service.verify_email(db_session, token="never-issued")

    assert exc_info.value.code == "invalid_verification_token"


async def test_resend_verification_invalidates_the_previous_link(db_session, sent_emails):
    await auth_service.signup(db_session, email="resend@example.com", password=TEST_PASSWORD)
    first_token = token_from_email(sent_emails[-1]["body"])

    await auth_service.resend_verification(db_session, email="resend@example.com")
    second_token = token_from_email(sent_emails[-1]["body"])

    with pytest.raises(AppError):
        await auth_service.verify_email(db_session, token=first_token)
    assert await auth_service.verify_email(db_session, token=second_token)


async def test_resend_verification_is_silent_for_unknown_addresses(db_session, sent_emails):
    await auth_service.resend_verification(db_session, email="nobody@example.com")

    assert sent_emails == []


async def test_resend_verification_is_silent_once_verified(db_session, sent_emails):
    await make_user(db_session, "already@example.com")

    await auth_service.resend_verification(db_session, email="already@example.com")

    assert sent_emails == []


# --- login ---


async def test_login_success(db_session):
    await make_user(db_session, "login@example.com")

    tokens = await auth_service.login(db_session, email="login@example.com", password=TEST_PASSWORD)

    assert tokens.access_token
    assert tokens.refresh_token


async def test_login_is_case_insensitive_on_email(db_session):
    await make_user(db_session, "case@example.com")

    assert await auth_service.login(db_session, email="CASE@Example.com", password=TEST_PASSWORD)


async def test_login_wrong_password(db_session):
    await make_user(db_session, "wrongpw@example.com")

    with pytest.raises(AppError) as exc_info:
        await auth_service.login(db_session, email="wrongpw@example.com", password="notthepassword")

    assert exc_info.value.code == "invalid_credentials"
    assert exc_info.value.status_code == 401


async def test_login_unknown_email(db_session):
    with pytest.raises(AppError) as exc_info:
        await auth_service.login(db_session, email="ghost@example.com", password=TEST_PASSWORD)

    assert exc_info.value.code == "invalid_credentials"


async def test_login_blocked_until_email_is_confirmed(db_session, sent_emails):
    await auth_service.signup(db_session, email="unconfirmed@example.com", password=TEST_PASSWORD)

    with pytest.raises(AppError) as exc_info:
        await auth_service.login(
            db_session, email="unconfirmed@example.com", password=TEST_PASSWORD
        )

    assert exc_info.value.code == "email_not_verified"
    assert exc_info.value.status_code == 403


async def test_google_only_account_cannot_log_in_with_a_password(db_session):
    await auth_service.sign_in_with_google(
        db_session, google_sub="google-123", email="googler@example.com"
    )

    with pytest.raises(AppError) as exc_info:
        await auth_service.login(db_session, email="googler@example.com", password=TEST_PASSWORD)

    assert exc_info.value.code == "invalid_credentials"


# --- changing a password while signed in ---


async def test_a_google_only_account_sets_its_first_password(db_session):
    tokens = await auth_service.sign_in_with_google(
        db_session, google_sub="google-pw", email="firstpw@example.com"
    )
    user_id = uuid.UUID(decode_access_token(tokens.access_token)["sub"])

    await auth_service.change_password(
        db_session, user_id=user_id, current_password=None, new_password="a-first-password"
    )

    assert await auth_service.login(
        db_session, email="firstpw@example.com", password="a-first-password"
    )
    assert (await auth_service.get_user(db_session, user_id=user_id)).has_password


async def test_changing_a_password_needs_the_current_one(db_session):
    user_id = await make_user(db_session, "change@example.com")

    for wrong in (None, "not-the-password"):
        with pytest.raises(AppError) as exc_info:
            await auth_service.change_password(
                db_session, user_id=user_id, current_password=wrong, new_password="a-new-password"
            )
        assert exc_info.value.code == "invalid_current_password"

    await auth_service.change_password(
        db_session, user_id=user_id, current_password=TEST_PASSWORD, new_password="a-new-password"
    )
    assert await auth_service.login(
        db_session, email="change@example.com", password="a-new-password"
    )


async def test_changing_a_password_signs_out_other_sessions(db_session):
    user_id = await make_user(db_session, "others@example.com")
    other = await auth_service.login(db_session, email="others@example.com", password=TEST_PASSWORD)

    fresh = await auth_service.change_password(
        db_session, user_id=user_id, current_password=TEST_PASSWORD, new_password="a-new-password"
    )

    with pytest.raises(AppError):
        await auth_service.refresh(db_session, refresh_token=other.refresh_token)
    assert await auth_service.refresh(db_session, refresh_token=fresh.refresh_token)


# --- password reset ---


async def test_forgot_password_sends_a_reset_link(db_session, sent_emails):
    await make_user(db_session, "forgot@example.com")

    await auth_service.forgot_password(db_session, email="forgot@example.com")

    assert len(sent_emails) == 1
    assert "/reset-password?token=" in sent_emails[0]["body"]


async def test_forgot_password_is_silent_for_unknown_addresses(db_session, sent_emails):
    await auth_service.forgot_password(db_session, email="nobody@example.com")

    assert sent_emails == []


async def test_reset_password_replaces_the_password(db_session, sent_emails):
    await make_user(db_session, "reset@example.com")
    await auth_service.forgot_password(db_session, email="reset@example.com")

    await auth_service.reset_password(
        db_session, token=token_from_email(sent_emails[-1]["body"]), password="a-brand-new-one"
    )

    assert await auth_service.login(
        db_session, email="reset@example.com", password="a-brand-new-one"
    )
    with pytest.raises(AppError):
        await auth_service.login(db_session, email="reset@example.com", password=TEST_PASSWORD)


async def test_reset_token_is_single_use(db_session, sent_emails):
    await make_user(db_session, "once-reset@example.com")
    await auth_service.forgot_password(db_session, email="once-reset@example.com")
    token = token_from_email(sent_emails[-1]["body"])
    await auth_service.reset_password(db_session, token=token, password="a-brand-new-one")

    with pytest.raises(AppError) as exc_info:
        await auth_service.reset_password(db_session, token=token, password="another-one")

    assert exc_info.value.code == "invalid_reset_token"


async def test_reset_password_revokes_existing_sessions(db_session, sent_emails):
    await make_user(db_session, "revoke@example.com")
    tokens = await auth_service.login(
        db_session, email="revoke@example.com", password=TEST_PASSWORD
    )
    await auth_service.forgot_password(db_session, email="revoke@example.com")

    fresh = await auth_service.reset_password(
        db_session, token=token_from_email(sent_emails[-1]["body"]), password="a-brand-new-one"
    )

    with pytest.raises(AppError) as exc_info:
        await auth_service.refresh(db_session, refresh_token=tokens.refresh_token)

    assert exc_info.value.code == "invalid_refresh_token"
    # The pair handed back by the reset itself must survive that sweep.
    assert await auth_service.refresh(db_session, refresh_token=fresh.refresh_token)


async def test_reset_also_confirms_an_unverified_address(db_session, sent_emails):
    await auth_service.signup(db_session, email="unverified@example.com", password=TEST_PASSWORD)
    await auth_service.forgot_password(db_session, email="unverified@example.com")

    await auth_service.reset_password(
        db_session, token=token_from_email(sent_emails[-1]["body"]), password="a-brand-new-one"
    )

    assert await auth_service.login(
        db_session, email="unverified@example.com", password="a-brand-new-one"
    )


# --- Google sign-in ---


async def test_google_sign_in_creates_a_verified_account(db_session):
    tokens = await auth_service.sign_in_with_google(
        db_session, google_sub="sub-new", email="fresh@example.com"
    )

    assert tokens.access_token
    user = await users_db.get_user_by_email(db_session, email="fresh@example.com")
    assert user.email_verified_at is not None
    assert user.google_sub == "sub-new"
    assert user.hashed_password is None


async def test_google_sign_in_links_to_an_existing_password_account(db_session):
    user_id = await make_user(db_session, "both@example.com")

    await auth_service.sign_in_with_google(
        db_session, google_sub="sub-link", email="both@example.com"
    )

    user = await users_db.get_user_by_id(db_session, user_id=user_id)
    assert user.google_sub == "sub-link"
    # Linking must not cost the account its password login.
    assert await auth_service.login(db_session, email="both@example.com", password=TEST_PASSWORD)


async def test_google_sign_in_is_idempotent(db_session):
    first = await auth_service.sign_in_with_google(
        db_session, google_sub="sub-same", email="repeat@example.com"
    )
    second = await auth_service.sign_in_with_google(
        db_session, google_sub="sub-same", email="repeat@example.com"
    )

    assert (
        decode_access_token(first.access_token)["sub"]
        == (decode_access_token(second.access_token)["sub"])
    )


async def test_google_sign_in_confirms_a_pending_account(db_session, sent_emails):
    """Whoever typed the password never proved they own the inbox, so Google
    confirming the address must not make that password usable."""
    await auth_service.signup(db_session, email="pending2@example.com", password=TEST_PASSWORD)

    tokens = await auth_service.sign_in_with_google(
        db_session, google_sub="sub-pending", email="pending2@example.com"
    )

    with pytest.raises(AppError) as exc_info:
        await auth_service.login(db_session, email="pending2@example.com", password=TEST_PASSWORD)
    assert exc_info.value.code == "invalid_credentials"
    user = await users_db.get_user_by_email(db_session, email="pending2@example.com")
    assert user.email_verified_at is not None
    assert user.hashed_password is None
    # The session Google just handed out still works.
    assert await auth_service.refresh(db_session, refresh_token=tokens.refresh_token)


async def test_google_sign_in_ends_older_sessions_of_an_unconfirmed_account(db_session):
    user = await users_db.create_user(db_session, email="stale@example.com")
    await users_db.create_refresh_token(
        db_session,
        user_id=user.id,
        token_hash=hash_opaque_token("planted"),
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )

    await auth_service.sign_in_with_google(
        db_session, google_sub="sub-stale", email="stale@example.com"
    )

    with pytest.raises(AppError) as exc_info:
        await auth_service.refresh(db_session, refresh_token="planted")
    assert exc_info.value.code == "invalid_refresh_token"


# --- refresh, logout, current user ---


async def test_refresh_success(db_session):
    await make_user(db_session, "refresh@example.com")
    tokens = await auth_service.login(
        db_session, email="refresh@example.com", password=TEST_PASSWORD
    )

    # Not asserting it differs from the original access token: minted in
    # the same second, the two JWTs carry identical iat/exp claims and are
    # byte-identical, that's expected, not a bug.
    assert await auth_service.refresh(db_session, refresh_token=tokens.refresh_token)


async def test_refresh_invalid_token(db_session):
    with pytest.raises(AppError) as exc_info:
        await auth_service.refresh(db_session, refresh_token="not-a-real-token")

    assert exc_info.value.code == "invalid_refresh_token"
    assert exc_info.value.status_code == 401


async def test_refresh_after_logout_fails(db_session):
    await make_user(db_session, "logout@example.com")
    tokens = await auth_service.login(
        db_session, email="logout@example.com", password=TEST_PASSWORD
    )

    await auth_service.logout(db_session, refresh_token=tokens.refresh_token)

    with pytest.raises(AppError) as exc_info:
        await auth_service.refresh(db_session, refresh_token=tokens.refresh_token)

    assert exc_info.value.code == "invalid_refresh_token"


async def test_logout_on_unknown_token_is_a_no_op(db_session):
    """Doesn't raise: logout isn't the place to reveal whether a token was
    ever valid."""
    await auth_service.logout(db_session, refresh_token="never-issued")


async def test_get_user_on_a_deleted_account_is_a_401(db_session):
    with pytest.raises(AppError) as exc_info:
        await auth_service.get_user(db_session, user_id=uuid.uuid4())

    assert exc_info.value.status_code == 401
