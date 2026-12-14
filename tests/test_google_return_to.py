from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings as app_config
from app.core.settings import settings
from app.main import create_app
from app.services import google_oauth

SITE = "https://inroad-web.netlify.app"
JOURNEYS = "https://inroad-journeys.netlify.app"
LOCAL = "http://localhost:3000"


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "test-client.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "google_client_secret", "test-secret")
    monkeypatch.setattr(settings, "jwt_secret", "test-jwt-secret-padded-to-32-bytes-min")
    monkeypatch.setattr(settings, "app_url", SITE)
    monkeypatch.setattr(app_config, "allowed_origins", (SITE, JOURNEYS, LOCAL))


@pytest.fixture
def client():
    return TestClient(create_app(), follow_redirects=False)


def state_of(response) -> str:
    return parse_qs(urlsplit(response.headers["location"]).query)["state"][0]


def test_state_without_a_frontend_carries_none():
    assert google_oauth.verify_state(google_oauth.create_state()) is None


def test_state_carries_the_frontend_it_started_from():
    assert google_oauth.verify_state(google_oauth.create_state(JOURNEYS)) == JOURNEYS


def test_only_listed_origins_are_accepted():
    assert google_oauth.frontend_for(JOURNEYS) == JOURNEYS
    assert google_oauth.frontend_for("https://evil.example") is None
    assert google_oauth.frontend_for(None, "") is None


def test_a_full_url_is_reduced_to_its_origin_and_case_is_ignored():
    assert google_oauth.frontend_for(f"{JOURNEYS.upper()}/login?next=/x") == JOURNEYS


def test_a_lookalike_with_userinfo_or_port_is_refused():
    assert google_oauth.frontend_for("https://inroad-journeys.netlify.app@evil.example") is None
    assert google_oauth.frontend_for("https://inroad-journeys.netlify.app:8443") is None


def test_the_first_listed_candidate_wins():
    assert google_oauth.frontend_for("https://evil.example", LOCAL, JOURNEYS) == LOCAL


def test_start_remembers_the_frontend_named_in_return_to(client):
    response = client.get("/api/auth/google/start", params={"return_to": JOURNEYS})

    assert response.status_code == 307
    assert response.headers["location"].startswith("https://accounts.google.com/")
    assert google_oauth.verify_state(state_of(response)) == JOURNEYS


def test_start_falls_back_to_the_referer(client):
    response = client.get("/api/auth/google/start", headers={"Referer": f"{JOURNEYS}/login"})

    assert google_oauth.verify_state(state_of(response)) == JOURNEYS


def test_start_ignores_an_unlisted_return_to(client):
    response = client.get("/api/auth/google/start", params={"return_to": "https://evil.example"})

    assert response.status_code == 307
    assert google_oauth.verify_state(state_of(response)) is None


def test_start_uses_the_next_candidate_when_return_to_is_unlisted(client):
    response = client.get(
        "/api/auth/google/start",
        params={"return_to": "https://evil.example"},
        headers={"Referer": f"{LOCAL}/login"},
    )

    assert google_oauth.verify_state(state_of(response)) == LOCAL


def test_callback_returns_to_the_frontend_that_started_the_sign_in(client):
    state = google_oauth.create_state(JOURNEYS)

    response = client.get(
        "/api/auth/google/callback", params={"error": "access_denied", "state": state}
    )

    assert response.headers["location"] == f"{JOURNEYS}/auth/callback#error=access_denied"


def test_callback_without_a_remembered_frontend_uses_app_url(client):
    state = google_oauth.create_state()

    response = client.get(
        "/api/auth/google/callback", params={"error": "access_denied", "state": state}
    )

    assert response.headers["location"] == f"{SITE}/auth/callback#error=access_denied"


def test_callback_with_a_forged_state_uses_app_url(client):
    response = client.get(
        "/api/auth/google/callback", params={"error": "access_denied", "state": "not-a-state"}
    )

    assert response.headers["location"] == f"{SITE}/auth/callback#error=access_denied"


def test_callback_drops_a_frontend_that_is_no_longer_allowed(client, monkeypatch):
    state = google_oauth.create_state(JOURNEYS)
    monkeypatch.setattr(app_config, "allowed_origins", (SITE,))

    response = client.get(
        "/api/auth/google/callback", params={"error": "access_denied", "state": state}
    )

    assert response.headers["location"] == f"{SITE}/auth/callback#error=access_denied"
