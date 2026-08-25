"""Apollo's OAuth flow, driven over httpx.MockTransport rather than the
network. Mirrors test_google_oauth.py's shape."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import jwt
import pytest

from app.core.errors import AppError
from app.core.settings import settings
from app.services.connectors import apollo_oauth

_CLIENT_ID = "test-apollo-client-id"


@pytest.fixture(autouse=True)
def apollo_settings(monkeypatch):
    monkeypatch.setattr(settings, "apollo_client_id", _CLIENT_ID)
    monkeypatch.setattr(settings, "apollo_client_secret", "test-secret")
    monkeypatch.setattr(
        settings,
        "apollo_redirect_uri",
        "http://127.0.0.1:8000/api/connections/apollo/oauth/callback",
    )
    monkeypatch.setattr(settings, "jwt_secret", "test-jwt-secret-padded-to-32-bytes-min")


def _patch_token_endpoint(monkeypatch, handler):
    def fake_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(apollo_oauth, "_client", fake_client)


def _token_response(
    status: int = 200,
    *,
    access_token: str = "access-1",
    refresh_token: str = "refresh-1",
    expires_in: int = 2592000,
):
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == apollo_oauth._TOKEN_URL
        return httpx.Response(
            status,
            json={
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": expires_in,
                "refresh_token": refresh_token,
            },
        )

    return handler


# --- state ---


def test_connect_state_roundtrips():
    user_id = uuid4()
    state = apollo_oauth.create_connect_state(user_id)

    assert apollo_oauth.verify_connect_state(state) == user_id


def test_connect_state_signed_with_another_secret_is_rejected(monkeypatch):
    state = apollo_oauth.create_connect_state(uuid4())
    monkeypatch.setattr(settings, "jwt_secret", "a-different-secret-padded-to-32-bytes")

    with pytest.raises(AppError) as exc_info:
        apollo_oauth.verify_connect_state(state)

    assert exc_info.value.code == "invalid_oauth_state"


def test_an_access_token_is_not_a_valid_connect_state():
    from app.core.security import create_access_token

    with pytest.raises(AppError):
        apollo_oauth.verify_connect_state(create_access_token(uuid4()))


def test_a_google_style_state_is_not_a_valid_connect_state():
    """Same secret and algorithm as google_oauth's state - the type claim is
    what keeps one from being spent as the other."""
    now = datetime.now(UTC)
    other_state = jwt.encode(
        {"type": "oauth_state", "iat": now, "exp": now + timedelta(minutes=10)},
        settings.jwt_secret,
        algorithm="HS256",
    )

    with pytest.raises(AppError):
        apollo_oauth.verify_connect_state(other_state)


def test_authorize_url_carries_the_client_and_state():
    url = apollo_oauth.authorize_url("the-state")

    assert url.startswith("https://app.apollo.io/#/oauth/authorize?")
    assert f"client_id={_CLIENT_ID}" in url
    assert "state=the-state" in url
    assert "response_type=code" in url


# --- code exchange ---


async def test_exchange_code_returns_tokens(monkeypatch):
    _patch_token_endpoint(
        monkeypatch,
        _token_response(access_token="a-token", refresh_token="r-token", expires_in=100),
    )

    tokens = await apollo_oauth.exchange_code("the-code")

    assert tokens.access_token == "a-token"
    assert tokens.refresh_token == "r-token"
    assert tokens.expires_at > datetime.now(UTC)
    assert tokens.expires_at < datetime.now(UTC) + timedelta(seconds=101)


async def test_exchange_code_surfaces_a_rejected_code(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    _patch_token_endpoint(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await apollo_oauth.exchange_code("stale-code")

    assert exc_info.value.code == "apollo_oauth_failed"


async def test_exchange_code_handles_a_response_missing_a_refresh_token(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": "only-this", "expires_in": 100})

    _patch_token_endpoint(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await apollo_oauth.exchange_code("the-code")

    assert exc_info.value.code == "apollo_oauth_failed"


async def test_exchange_code_handles_an_unreachable_apollo(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    _patch_token_endpoint(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await apollo_oauth.exchange_code("the-code")

    assert exc_info.value.status_code == 502


# --- refresh ---


async def test_refresh_tokens_returns_a_fresh_pair(monkeypatch):
    _patch_token_endpoint(
        monkeypatch, _token_response(access_token="fresh-access", refresh_token="fresh-refresh")
    )

    tokens = await apollo_oauth.refresh_tokens("stale-refresh")

    assert tokens.access_token == "fresh-access"
    assert tokens.refresh_token == "fresh-refresh"


async def test_refresh_tokens_surfaces_a_revoked_refresh_token(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    _patch_token_endpoint(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await apollo_oauth.refresh_tokens("revoked-refresh")

    assert exc_info.value.code == "apollo_oauth_failed"
