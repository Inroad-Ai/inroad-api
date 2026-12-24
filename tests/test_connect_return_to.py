"""Connecting Gmail or Apollo returns to the site it was started on."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.auth import require_user_id
from app.core.config import settings as app_config
from app.core.settings import settings
from app.main import create_app

SITE = "https://inroad-journeys.netlify.app"
ZETA = "https://inroad-web-zeta.vercel.app"


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "test-client.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "google_client_secret", "test-secret")
    monkeypatch.setattr(settings, "gmail_redirect_uri", "http://testserver/callback")
    monkeypatch.setattr(settings, "jwt_secret", "test-jwt-secret-padded-to-32-bytes-min")
    monkeypatch.setattr(settings, "app_url", SITE)
    monkeypatch.setattr(app_config, "allowed_origins", (SITE, ZETA))


@pytest.fixture
def client():
    app = create_app()
    app.dependency_overrides[require_user_id] = lambda: uuid4()
    return TestClient(app, follow_redirects=False)


def _landing(client, headers) -> str:
    """Starts a connect, then comes back from Google with a refusal."""
    started = client.post("/api/connections/gmail/oauth/start", headers=headers)
    state = parse_qs(urlsplit(started.json()["authorize_url"]).query)["state"][0]
    back = client.get(
        "/api/connections/gmail/oauth/callback",
        params={"state": state, "error": "access_denied"},
    )
    parts = urlsplit(back.headers["location"])
    return f"{parts.scheme}://{parts.netloc}"


def test_it_returns_to_the_site_it_started_on(client):
    assert _landing(client, {"Origin": ZETA}) == ZETA


def test_an_unlisted_or_missing_site_falls_back_to_the_app_url(client):
    assert _landing(client, {"Origin": "https://evil.example"}) == SITE
    assert _landing(client, {}) == SITE


def test_a_forged_state_falls_back_to_the_app_url(client):
    back = client.get(
        "/api/connections/gmail/oauth/callback", params={"state": "forged", "error": "x"}
    )
    assert back.headers["location"].startswith(SITE)
