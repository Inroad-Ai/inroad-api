"""Gmail's OAuth flow, driven over httpx.MockTransport rather than the
network. Mirrors test_apollo_oauth.py's shape."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.core.errors import AppError
from app.core.settings import settings
from app.services.connectors import gmail_oauth

_CLIENT_ID = "test-google-client-id"
_REDIRECT = "http://127.0.0.1:8000/api/connections/gmail/oauth/callback"


@pytest.fixture(autouse=True)
def gmail_settings(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", _CLIENT_ID)
    monkeypatch.setattr(settings, "google_client_secret", "test-secret")
    monkeypatch.setattr(settings, "gmail_redirect_uri", _REDIRECT)


def _patch_token_endpoint(monkeypatch, handler):
    def fake_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(gmail_oauth, "_client", fake_client)


def test_authorize_url_asks_for_compose_offline_and_forced_consent():
    url = gmail_oauth.authorize_url("the-state")

    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert "gmail.compose" in url
    # Without both of these Google hands back no refresh token on a
    # reconnect, and the connection dies an hour later with nothing to
    # renew it.
    assert "access_type=offline" in url
    assert "prompt=consent" in url
    assert "state=the-state" in url


def test_authorize_url_does_not_ask_for_send_or_read_scopes():
    url = gmail_oauth.authorize_url("the-state")

    assert "gmail.readonly" not in url
    assert "gmail.modify" not in url
    assert "mail.google.com" not in url


def test_is_configured_needs_the_redirect_uri_too(monkeypatch):
    monkeypatch.setattr(settings, "gmail_redirect_uri", "")

    assert gmail_oauth.is_configured() is False


async def test_exchange_code_returns_tokens(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == gmail_oauth._TOKEN_URL
        return httpx.Response(
            200,
            json={
                "access_token": "a-token",
                "refresh_token": "r-token",
                "expires_in": 3599,
                "token_type": "Bearer",
            },
        )

    _patch_token_endpoint(monkeypatch, handler)

    tokens = await gmail_oauth.exchange_code("the-code")

    assert tokens.access_token == "a-token"
    assert tokens.refresh_token == "r-token"
    assert tokens.expires_at > datetime.now(UTC)


async def test_a_consent_without_offline_access_is_refused(monkeypatch):
    """Google omits refresh_token when the consent didn't grant offline
    access. Storing the access token alone would look connected and stop
    working within the hour."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": "a-token", "expires_in": 3599})

    _patch_token_endpoint(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await gmail_oauth.exchange_code("the-code")

    assert exc_info.value.code == "gmail_oauth_failed"


async def test_refresh_carries_the_existing_refresh_token_forward(monkeypatch):
    """Google's refresh response has no refresh_token in it. Persisting the
    response as-is would blank the stored one and break every later
    refresh."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": "fresh-token", "expires_in": 3599})

    _patch_token_endpoint(monkeypatch, handler)

    tokens = await gmail_oauth.refresh_tokens("the-original-refresh-token")

    assert tokens.access_token == "fresh-token"
    assert tokens.refresh_token == "the-original-refresh-token"
    assert tokens.expires_at < datetime.now(UTC) + timedelta(seconds=3600)


async def test_a_rejected_refresh_token_surfaces(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    _patch_token_endpoint(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await gmail_oauth.refresh_tokens("revoked")

    assert exc_info.value.code == "gmail_oauth_failed"


async def test_an_unreachable_token_endpoint_surfaces(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host")

    _patch_token_endpoint(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await gmail_oauth.exchange_code("the-code")

    assert exc_info.value.code == "gmail_oauth_failed"
