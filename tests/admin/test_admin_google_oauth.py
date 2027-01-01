from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.admin_security import browser_digest
from app.core.errors import AppError
from app.core.settings import settings
from app.db.session import get_db
from app.routers.admin import auth
from app.services import google_oauth

_DIGEST = browser_digest("k" * 43)


def _state() -> str:
    return google_oauth.create_state(
        state_type="admin_oauth_state",
        secret=settings.admin_jwt_secret,
        browser_digest=_DIGEST,
    )


@pytest.fixture
def oauth_app(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "test-google-client")
    monkeypatch.setattr(settings, "google_client_secret", "test-google-secret")
    monkeypatch.setattr(settings, "jwt_secret", "user-session-secret-for-tests-123456")
    monkeypatch.setattr(settings, "admin_jwt_secret", "admin-session-secret-for-tests-123456")
    monkeypatch.setattr(
        settings,
        "admin_google_redirect_uri",
        "https://admin-api.example.com/admin/auth/google/callback",
    )
    monkeypatch.setattr(settings, "admin_app_url", "https://admin.example.com")
    app = FastAPI()
    app.include_router(auth.router)

    async def test_db():
        yield None

    app.dependency_overrides[get_db] = test_db
    return app


@pytest.mark.asyncio
async def test_admin_start_redirects_with_admin_state_and_callback(oauth_app):
    async with AsyncClient(
        transport=ASGITransport(app=oauth_app), base_url="http://test"
    ) as client:
        response = await client.get("/admin/auth/google/start", params={"browser": _DIGEST})
    assert response.status_code == 307
    location = urlsplit(response.headers["location"])
    assert location.netloc == "accounts.google.com"
    params = parse_qs(location.query)
    assert params["redirect_uri"] == [settings.admin_google_redirect_uri]
    assert (
        google_oauth.state_browser_digest(
            params["state"][0], state_type="admin_oauth_state", secret=settings.admin_jwt_secret
        )
        == _DIGEST
    )
    with pytest.raises(AppError):
        google_oauth.verify_state(params["state"][0])


@pytest.mark.asyncio
async def test_admin_callback_uses_admin_redirect_for_exchange(oauth_app, monkeypatch):
    exchange = AsyncMock(
        return_value=google_oauth.GoogleIdentity(sub="1", email="staff@example.com")
    )
    issue = AsyncMock(return_value="one-time-handoff-code")
    monkeypatch.setattr(google_oauth, "exchange_code", exchange)
    monkeypatch.setattr(auth.admin_auth, "issue_login_code", issue)
    state = _state()
    async with AsyncClient(
        transport=ASGITransport(app=oauth_app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/admin/auth/google/callback", params={"code": "code", "state": state}
        )
    assert response.status_code == 307
    assert response.headers["location"] == (
        "https://admin.example.com/auth/callback?code=one-time-handoff-code"
    )
    exchange.assert_awaited_once_with("code", redirect_uri=settings.admin_google_redirect_uri)
    assert issue.await_args.kwargs["email"] == "staff@example.com"
    assert issue.await_args.kwargs["digest"] == _DIGEST


@pytest.mark.asyncio
async def test_admin_callback_refuses_normal_user_state(oauth_app, monkeypatch):
    exchange = AsyncMock()
    monkeypatch.setattr(google_oauth, "exchange_code", exchange)
    async with AsyncClient(
        transport=ASGITransport(app=oauth_app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/admin/auth/google/callback",
            params={"code": "code", "state": google_oauth.create_state()},
        )
    assert response.status_code == 307
    assert parse_qs(urlsplit(response.headers["location"]).query) == {
        "error": ["invalid_oauth_state"]
    }
    exchange.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("browser", [None, "", "abc", "Z" * 64, "a" * 65])
async def test_admin_start_needs_a_well_formed_digest(oauth_app, browser):
    async with AsyncClient(
        transport=ASGITransport(app=oauth_app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/admin/auth/google/start", params={} if browser is None else {"browser": browser}
        )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_admin_callback_refuses_a_state_without_a_browser(oauth_app, monkeypatch):
    exchange = AsyncMock()
    monkeypatch.setattr(google_oauth, "exchange_code", exchange)
    state = google_oauth.create_state(
        state_type="admin_oauth_state", secret=settings.admin_jwt_secret
    )
    async with AsyncClient(
        transport=ASGITransport(app=oauth_app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/admin/auth/google/callback", params={"code": "code", "state": state}
        )
    assert "error=invalid_oauth_state" in response.headers["location"]
    exchange.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("browser_key", [None, "short"])
async def test_admin_exchange_needs_the_browser_key(oauth_app, browser_key):
    body = {"code": "c" * 43} | ({} if browser_key is None else {"browser_key": browser_key})
    async with AsyncClient(
        transport=ASGITransport(app=oauth_app), base_url="http://test"
    ) as client:
        response = await client.post("/admin/auth/exchange", json=body)
    assert response.status_code == 422
