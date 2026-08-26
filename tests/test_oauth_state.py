"""The signed state every connector's OAuth flow round-trips through. Lives
here rather than in one connector's test file because both Apollo and Gmail
spend it, and the type claim is what keeps one from being spent as the
other."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest

from app.core.errors import AppError
from app.core.settings import settings
from app.services.connectors.oauth import create_connect_state, verify_connect_state


@pytest.fixture(autouse=True)
def jwt_settings(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", "test-jwt-secret-padded-to-32-bytes-min")


def test_connect_state_roundtrips():
    user_id = uuid4()
    state = create_connect_state(user_id, provider="apollo")

    assert verify_connect_state(state, provider="apollo") == user_id


def test_state_minted_for_one_provider_is_rejected_by_another():
    state = create_connect_state(uuid4(), provider="apollo")

    with pytest.raises(AppError) as exc_info:
        verify_connect_state(state, provider="gmail")

    assert exc_info.value.code == "invalid_oauth_state"


def test_connect_state_signed_with_another_secret_is_rejected(monkeypatch):
    state = create_connect_state(uuid4(), provider="gmail")
    monkeypatch.setattr(settings, "jwt_secret", "a-different-secret-padded-to-32-bytes")

    with pytest.raises(AppError) as exc_info:
        verify_connect_state(state, provider="gmail")

    assert exc_info.value.code == "invalid_oauth_state"


def test_an_access_token_is_not_a_valid_connect_state():
    from app.core.security import create_access_token

    with pytest.raises(AppError):
        verify_connect_state(create_access_token(uuid4()), provider="apollo")


def test_a_google_signin_state_is_not_a_valid_connect_state():
    """Same secret and algorithm as google_oauth's sign-in state - only the
    type claim separates them."""
    now = datetime.now(UTC)
    other_state = jwt.encode(
        {"type": "oauth_state", "iat": now, "exp": now + timedelta(minutes=10)},
        settings.jwt_secret,
        algorithm="HS256",
    )

    with pytest.raises(AppError):
        verify_connect_state(other_state, provider="gmail")


def test_an_expired_state_is_rejected(monkeypatch):
    now = datetime.now(UTC)
    expired = jwt.encode(
        {
            "type": "gmail_connect_state",
            "sub": str(uuid4()),
            "iat": now - timedelta(minutes=30),
            "exp": now - timedelta(minutes=20),
        },
        settings.jwt_secret,
        algorithm="HS256",
    )

    with pytest.raises(AppError):
        verify_connect_state(expired, provider="gmail")
