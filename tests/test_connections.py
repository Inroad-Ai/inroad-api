"""Exercised against a real Postgres db_session (see conftest.py), since
this suite mocks httpx rather than the DB. Service functions are called
directly, not through the ASGI layer, matching this suite's convention for
anything that needs a real async SQLAlchemy session."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet

from app.core.errors import AppError
from app.core.settings import settings
from app.services.connectors import connections as connections_service
from app.services.connectors.oauth import OAuthTokens
from tests.helpers import make_user


@pytest.fixture(autouse=True)
def fernet_settings(monkeypatch):
    monkeypatch.setattr(settings, "fernet_key", Fernet.generate_key().decode())


def _client_for(
    handler: httpx.MockTransport | None = None, *, status: int = 200
) -> httpx.AsyncClient:
    def default_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler or default_handler))


def _tokens(
    *, access_token: str = "access-1", refresh_token: str = "refresh-1", ttl_seconds: int = 3600
) -> OAuthTokens:
    return OAuthTokens(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
    )


# --- api-key path: no real provider uses this today (Apollo moved to OAuth),
# so these exercise the mechanism generically with a fake provider rather
# than a real one. ---


async def test_save_connection_rejects_a_provider_that_uses_oauth(db_session):
    user_id = await make_user(db_session, "apollo-user@example.com")

    with pytest.raises(AppError) as exc_info:
        await connections_service.save_connection(
            db_session, user_id=user_id, provider="apollo", api_key="sk-live", client=_client_for()
        )

    assert exc_info.value.code == "provider_uses_oauth"


async def test_save_connection_persists_the_key_encrypted(db_session, monkeypatch):
    user_id = await make_user(db_session, "fake-user@example.com")

    async def always_valid(api_key, client):
        return True

    monkeypatch.setitem(connections_service._VALIDATORS, "fake", always_valid)

    connection = await connections_service.save_connection(
        db_session,
        user_id=user_id,
        provider="fake",
        api_key="sk-live-real-key",
        client=_client_for(),
    )

    assert connection.encrypted_api_key != "sk-live-real-key"
    decrypted = await connections_service.get_decrypted_key(
        db_session, user_id=user_id, provider="fake"
    )
    assert decrypted == "sk-live-real-key"


async def test_save_connection_rejects_an_invalid_key(db_session, monkeypatch):
    async def always_invalid(api_key, client):
        return False

    monkeypatch.setitem(connections_service._VALIDATORS, "fake", always_invalid)
    user_id = await make_user(db_session, "fake-user@example.com")

    with pytest.raises(AppError) as exc_info:
        await connections_service.save_connection(
            db_session, user_id=user_id, provider="fake", api_key="sk-bad-key", client=_client_for()
        )

    assert exc_info.value.code == "connection_invalid"
    decrypted = await connections_service.get_decrypted_key(
        db_session, user_id=user_id, provider="fake"
    )
    assert decrypted is None


# --- oauth path: Apollo today. ---


async def test_save_oauth_connection_persists_tokens_encrypted(db_session):
    user_id = await make_user(db_session, "apollo-user@example.com")

    connection = await connections_service.save_oauth_connection(
        db_session, user_id=user_id, provider="apollo", tokens=_tokens(access_token="real-access")
    )

    assert connection.encrypted_access_token != "real-access"
    token = await connections_service.get_valid_oauth_access_token(
        db_session, user_id=user_id, provider="apollo"
    )
    assert token == "real-access"


async def test_get_valid_oauth_access_token_returns_none_when_never_connected(db_session):
    user_id = await make_user(db_session, "apollo-user@example.com")

    token = await connections_service.get_valid_oauth_access_token(
        db_session, user_id=user_id, provider="apollo"
    )

    assert token is None


async def test_get_valid_oauth_access_token_refreshes_a_near_expiry_token(db_session, monkeypatch):
    user_id = await make_user(db_session, "apollo-user@example.com")
    await connections_service.save_oauth_connection(
        db_session,
        user_id=user_id,
        provider="apollo",
        tokens=_tokens(access_token="stale-access", refresh_token="refresh-1", ttl_seconds=60),
    )

    async def fake_refresh(refresh_token):
        assert refresh_token == "refresh-1"
        return _tokens(access_token="fresh-access", refresh_token="refresh-2")

    monkeypatch.setattr(connections_service.apollo_oauth, "refresh_tokens", fake_refresh)

    token = await connections_service.get_valid_oauth_access_token(
        db_session, user_id=user_id, provider="apollo"
    )

    assert token == "fresh-access"
    # The refreshed pair is persisted, not just handed back once.
    token_again = await connections_service.get_valid_oauth_access_token(
        db_session, user_id=user_id, provider="apollo"
    )
    assert token_again == "fresh-access"


# --- disconnect / list: provider-agnostic, exercised against apollo (oauth-shaped rows). ---


async def test_saving_again_replaces_rather_than_duplicates(db_session):
    user_id = await make_user(db_session, "apollo-user@example.com")
    await connections_service.save_oauth_connection(
        db_session, user_id=user_id, provider="apollo", tokens=_tokens(access_token="first")
    )

    await connections_service.save_oauth_connection(
        db_session, user_id=user_id, provider="apollo", tokens=_tokens(access_token="second")
    )

    connections = await connections_service.list_connection_status(db_session, user_id=user_id)
    assert len(connections) == 1
    token = await connections_service.get_valid_oauth_access_token(
        db_session, user_id=user_id, provider="apollo"
    )
    assert token == "second"


async def test_delete_connection_then_delete_again_404s(db_session):
    user_id = await make_user(db_session, "apollo-user@example.com")
    await connections_service.save_oauth_connection(
        db_session, user_id=user_id, provider="apollo", tokens=_tokens()
    )

    await connections_service.delete_connection(db_session, user_id=user_id, provider="apollo")

    with pytest.raises(AppError) as exc_info:
        await connections_service.delete_connection(db_session, user_id=user_id, provider="apollo")
    assert exc_info.value.code == "connection_not_found"


async def test_list_connection_status_is_scoped_to_the_caller(db_session):
    user_a = await make_user(db_session, "user-a@example.com")
    user_b = await make_user(db_session, "user-b@example.com")
    await connections_service.save_oauth_connection(
        db_session, user_id=user_a, provider="apollo", tokens=_tokens()
    )

    connections_for_b = await connections_service.list_connection_status(db_session, user_id=user_b)

    assert connections_for_b == []


# --------------------------------------------------------------------------
# the OAuth callback's redirect back to the frontend
# --------------------------------------------------------------------------


async def test_a_crafted_callback_error_cannot_forge_a_successful_connect():
    """`error` is whatever the provider put in the callback. Interpolated
    raw, an `&` in it appends query params of its own - `connected=gmail`
    among them, which the integrations page reads as a success."""
    from app.routers.connections import oauth_callback

    response = await oauth_callback(
        provider="gmail",
        db=None,
        code=None,
        state=None,
        error="denied&connected=gmail",
    )

    location = response.headers["location"]
    assert "connected=gmail" not in location.split("connect_error=")[1]
    assert "%26connected%3Dgmail" in location or "denied%26connected" in location


async def test_a_cancelled_callback_names_the_provider():
    from app.routers.connections import oauth_callback

    response = await oauth_callback(provider="apollo", db=None, code=None, state=None, error=None)

    location = response.headers["location"]
    assert "connect_error=cancelled" in location
    assert "provider=apollo" in location


async def test_a_connect_started_from_onboarding_lands_back_on_onboarding():
    from uuid import uuid4

    from app.routers.connections import oauth_callback
    from app.services.connectors.oauth import create_connect_state

    state = create_connect_state(uuid4(), provider="gmail", return_to="onboarding")
    response = await oauth_callback(provider="gmail", db=None, code=None, state=state, error="x")

    assert response.headers["location"].startswith(
        f"{settings.app_url.rstrip('/')}/onboarding/connect?"
    )


async def test_a_forged_return_target_falls_back_to_integrations():
    import jwt

    from app.routers.connections import oauth_callback

    forged = jwt.encode(
        {"type": "gmail_connect_state", "sub": "x", "return_to": "onboarding"},
        "not-the-secret",
        algorithm="HS256",
    )
    response = await oauth_callback(provider="gmail", db=None, code=None, state=forged, error="x")

    assert response.headers["location"].startswith(f"{settings.app_url.rstrip('/')}/integrations?")
