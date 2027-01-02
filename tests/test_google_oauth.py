"""Google sign-in, driven over httpx.MockTransport rather than the network.

id_tokens are signed with a throwaway RSA key generated here and handed to
the verifier as its JWKS, so signature, audience, and issuer checks run for
real instead of being stubbed out - those checks are the security boundary
of this flow.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.errors import AppError
from app.core.settings import settings
from app.services import google_oauth

_CLIENT_ID = "test-client-id.apps.googleusercontent.com"


@pytest.fixture(autouse=True)
def google_settings(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", _CLIENT_ID)
    monkeypatch.setattr(settings, "google_client_secret", "test-secret")
    # 32+ bytes, or PyJWT warns the HMAC key is too short for SHA256.
    monkeypatch.setattr(settings, "jwt_secret", "test-jwt-secret-padded-to-32-bytes-min")


@pytest.fixture(scope="module")
def signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(autouse=True)
def patch_jwks(monkeypatch, signing_key):
    class FakeJWKSClient:
        def get_signing_key_from_jwt(self, token):
            class _Key:
                key = signing_key.public_key()

            return _Key()

    monkeypatch.setattr(google_oauth, "_jwks_client", lambda: FakeJWKSClient())


def _id_token(signing_key, **overrides) -> str:
    now = datetime.now(UTC)
    claims = {
        "iss": "https://accounts.google.com",
        "aud": _CLIENT_ID,
        "sub": "google-sub-1",
        "email": "user@example.com",
        "email_verified": True,
        "iat": now,
        "exp": now + timedelta(hours=1),
    }
    claims.update(overrides)
    return jwt.encode(claims, signing_key, algorithm="RS256")


def _patch_token_endpoint(monkeypatch, handler):
    def fake_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(google_oauth, "_client", fake_client)


def _token_response(id_token: str, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://oauth2.googleapis.com/token"
        return httpx.Response(status, json={"id_token": id_token})

    return handler


# --- state ---


def test_state_roundtrips():
    google_oauth.verify_state(google_oauth.create_state())


def test_state_signed_with_another_secret_is_rejected(monkeypatch):
    state = google_oauth.create_state()
    monkeypatch.setattr(settings, "jwt_secret", "a-different-secret-padded-to-32-bytes")

    with pytest.raises(AppError) as exc_info:
        google_oauth.verify_state(state)

    assert exc_info.value.code == "invalid_oauth_state"


def test_an_access_token_is_not_a_valid_state():
    """Same secret and algorithm, different purpose - the type claim is what
    keeps one from being spent as the other."""
    from uuid import uuid4

    from app.core.security import create_access_token

    with pytest.raises(AppError):
        google_oauth.verify_state(create_access_token(uuid4()))


def test_authorize_url_carries_the_client_and_state():
    url = google_oauth.authorize_url("the-state")

    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert f"client_id={_CLIENT_ID}" in url
    assert "state=the-state" in url
    assert "scope=openid+email+profile" in url


# --- code exchange ---


async def test_exchange_code_returns_the_identity(monkeypatch, signing_key):
    _patch_token_endpoint(monkeypatch, _token_response(_id_token(signing_key)))

    identity = await google_oauth.exchange_code("the-code")

    assert identity.sub == "google-sub-1"
    assert identity.email == "user@example.com"


async def test_exchange_code_uses_explicit_redirect_uri(monkeypatch, signing_key):
    redirect = "https://admin-api.example.com/admin/auth/google/callback"

    def handler(request):
        assert parse_qs(request.content.decode())["redirect_uri"] == [redirect]
        return _token_response(_id_token(signing_key))(request)

    _patch_token_endpoint(monkeypatch, handler)
    identity = await google_oauth.exchange_code("the-code", redirect_uri=redirect)
    assert identity.email == "user@example.com"


async def test_exchange_code_rejects_an_unverified_google_email(monkeypatch, signing_key):
    _patch_token_endpoint(
        monkeypatch, _token_response(_id_token(signing_key, email_verified=False))
    )

    with pytest.raises(AppError) as exc_info:
        await google_oauth.exchange_code("the-code")

    assert exc_info.value.code == "google_email_unverified"


async def test_exchange_code_rejects_a_token_for_another_client(monkeypatch, signing_key):
    _patch_token_endpoint(monkeypatch, _token_response(_id_token(signing_key, aud="someone-else")))

    with pytest.raises(AppError) as exc_info:
        await google_oauth.exchange_code("the-code")

    assert exc_info.value.code == "google_oauth_failed"


async def test_exchange_code_rejects_a_token_from_another_issuer(monkeypatch, signing_key):
    _patch_token_endpoint(
        monkeypatch, _token_response(_id_token(signing_key, iss="https://evil.example"))
    )

    with pytest.raises(AppError):
        await google_oauth.exchange_code("the-code")


async def test_exchange_code_rejects_an_expired_token(monkeypatch, signing_key):
    past = datetime.now(UTC) - timedelta(hours=2)
    _patch_token_endpoint(
        monkeypatch,
        _token_response(_id_token(signing_key, iat=past, exp=past + timedelta(minutes=5))),
    )

    with pytest.raises(AppError):
        await google_oauth.exchange_code("the-code")


async def test_exchange_code_surfaces_a_rejected_code(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    _patch_token_endpoint(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await google_oauth.exchange_code("stale-code")

    assert exc_info.value.code == "google_oauth_failed"


async def test_exchange_code_handles_a_response_with_no_id_token(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"access_token": "only-this"})

    _patch_token_endpoint(monkeypatch, handler)

    with pytest.raises(AppError):
        await google_oauth.exchange_code("the-code")


async def test_exchange_code_handles_an_unreachable_google(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    _patch_token_endpoint(monkeypatch, handler)

    with pytest.raises(AppError) as exc_info:
        await google_oauth.exchange_code("the-code")

    assert exc_info.value.status_code == 502
