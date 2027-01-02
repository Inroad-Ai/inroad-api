"""A connect or sign-in can only be finished by whoever started it, once."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.auth import require_user_id
from app.core.config import settings as app_config
from app.core.errors import AppError
from app.core.settings import settings
from app.db.session import get_db
from app.main import create_app
from app.schemas.auth import TokenPair
from app.services import auth as auth_service
from app.services import google_oauth
from app.services.connectors import connections as connections_service
from app.services.connectors.oauth import create_connect_state

SITE = "https://app.example.com"
PROVIDERS = ("gmail", "apollo")


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "test-client.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "google_client_secret", "test-secret")
    monkeypatch.setattr(
        settings, "google_redirect_uri", "http://testserver/api/auth/google/callback"
    )
    monkeypatch.setattr(
        settings,
        "jwt_secret",
        "test-jwt-secret-padded-to-32-bytes-min",  # gitleaks:allow
    )
    monkeypatch.setattr(settings, "app_url", SITE)
    monkeypatch.setattr(app_config, "allowed_origins", (SITE,))


@pytest.fixture
def saved(monkeypatch) -> list[tuple]:
    """Stands in for the provider exchange and the write, recording whose account got it."""
    written: list[tuple] = []

    async def exchange(code: str):
        return f"tokens-for-{code}"

    async def save(db, *, user_id, provider, tokens):
        written.append((user_id, provider, tokens))
        return {"provider": provider, "status": "connected"}

    for provider in PROVIDERS:
        monkeypatch.setattr(connections_service._OAUTH_MODULES[provider], "exchange_code", exchange)
    monkeypatch.setattr(connections_service, "save_oauth_connection", save)
    return written


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_the_user_who_started_a_connect_can_finish_it(saved, provider):
    user_id = uuid4()
    state = create_connect_state(user_id, provider=provider)

    await connections_service.complete_oauth(
        None, provider=provider, code="abc", state=state, user_id=user_id
    )

    assert saved == [(user_id, provider, "tokens-for-abc")]


@pytest.mark.parametrize("provider", PROVIDERS)
async def test_another_user_cannot_finish_a_connect(saved, provider):
    state = create_connect_state(uuid4(), provider=provider)

    with pytest.raises(AppError) as exc_info:
        await connections_service.complete_oauth(
            None, provider=provider, code="abc", state=state, user_id=uuid4()
        )

    assert exc_info.value.code == "oauth_wrong_account"
    assert saved == []


async def test_a_connect_link_works_once(saved):
    user_id = uuid4()
    state = create_connect_state(user_id, provider="gmail")
    finish = {"provider": "gmail", "state": state, "user_id": user_id}
    await connections_service.complete_oauth(None, code="abc", **finish)

    with pytest.raises(AppError) as exc_info:
        await connections_service.complete_oauth(None, code="def", **finish)

    assert exc_info.value.code == "invalid_oauth_state"
    assert len(saved) == 1


@pytest.mark.parametrize("provider", PROVIDERS)
def test_the_provider_callback_saves_nothing_and_hands_back_to_the_site(saved, provider):
    client = TestClient(create_app(), follow_redirects=False)
    state = create_connect_state(uuid4(), provider=provider)

    response = client.get(
        f"/api/connections/{provider}/oauth/callback", params={"code": "abc", "state": state}
    )

    landed = urlsplit(response.headers["location"])
    assert f"{landed.scheme}://{landed.netloc}{landed.path}" == f"{SITE}/integrations"
    assert parse_qs(landed.query) == {
        "provider": [provider],
        "connect_code": ["abc"],
        "connect_state": [state],
    }
    assert saved == []


def test_finishing_a_connect_needs_a_login(saved):
    client = TestClient(create_app())

    response = client.post(
        "/api/connections/gmail/oauth/complete", json={"code": "abc", "state": "x"}
    )

    assert response.status_code == 401
    assert saved == []


def test_the_complete_route_passes_the_signed_in_user(saved):
    app = create_app()
    app.dependency_overrides[require_user_id] = lambda: uuid4()
    app.dependency_overrides[get_db] = lambda: None
    state = create_connect_state(uuid4(), provider="gmail")

    response = TestClient(app).post(
        "/api/connections/gmail/oauth/complete", json={"code": "abc", "state": state}
    )

    assert response.status_code == 403
    assert saved == []


# --- Google sign-in ---


@pytest.fixture
def signed_in(monkeypatch) -> list[str]:
    emails: list[str] = []

    async def exchange(code: str):
        return google_oauth.GoogleIdentity(sub="sub", email="person@example.com")

    async def sign_in(db, *, google_sub, email, name=None):
        emails.append(email)
        return TokenPair(access_token="access", refresh_token="refresh")

    monkeypatch.setattr(google_oauth, "exchange_code", exchange)
    monkeypatch.setattr(auth_service, "sign_in_with_google", sign_in)
    return emails


def _browser() -> TestClient:
    app = create_app()
    app.dependency_overrides[get_db] = lambda: None
    return TestClient(app, follow_redirects=False)


def _start(browser: TestClient) -> str:
    response = browser.get("/api/auth/google/start")
    return parse_qs(urlsplit(response.headers["location"]).query)["state"][0]


def _finish(browser: TestClient, state: str) -> dict[str, list[str]]:
    response = browser.get("/api/auth/google/callback", params={"code": "c", "state": state})
    return parse_qs(urlsplit(response.headers["location"]).fragment)


def test_the_browser_that_started_a_sign_in_can_finish_it(signed_in):
    browser = _browser()

    result = _finish(browser, _start(browser))

    assert result["access_token"] == ["access"]
    assert signed_in == ["person@example.com"]


def test_another_browser_cannot_finish_a_sign_in(signed_in):
    state = _start(_browser())
    other = _browser()
    _start(other)

    for browser in (other, _browser()):
        assert _finish(browser, state) == {"error": ["invalid_oauth_state"]}
    assert signed_in == []


def test_a_sign_in_link_works_once(signed_in):
    browser = _browser()
    state = _start(browser)
    [(name, key)] = browser.cookies.items()
    _finish(browser, state)
    assert not browser.cookies

    browser.cookies.set(name, key, path="/api/auth/google")

    assert _finish(browser, state) == {"error": ["invalid_oauth_state"]}
    assert len(signed_in) == 1


@pytest.mark.parametrize("finish_first", [0, 1])
def test_sign_ins_started_twice_in_one_browser_can_both_finish(signed_in, finish_first):
    """A double click, or the sign-in page open in two tabs."""
    browser = _browser()
    states = [_start(browser), _start(browser)]

    for state in (states[finish_first], states[1 - finish_first]):
        assert _finish(browser, state)["access_token"] == ["access"]
    assert len(signed_in) == 2


def test_one_attempts_key_does_not_finish_another(signed_in):
    browser, other = _browser(), _browser()
    state = _start(browser)
    _start(other)
    [(name, _)], [(_, other_key)] = browser.cookies.items(), other.cookies.items()
    thief = _browser()
    thief.cookies.set(name, other_key, path="/api/auth/google")

    assert _finish(thief, state) == {"error": ["invalid_oauth_state"]}
    assert signed_in == []


def test_the_sign_in_cookie_is_short_lived_and_hidden_from_scripts(monkeypatch):
    monkeypatch.setattr(settings, "google_redirect_uri", "https://api.example.com/callback")

    cookie = _browser().get("/api/auth/google/start").headers["set-cookie"].lower()

    for part in ("httponly", "secure", "samesite=lax", "max-age=600", "path=/api/auth/google"):
        assert part in cookie
