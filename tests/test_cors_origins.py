import pytest
from fastapi.testclient import TestClient

from app.core.config import _origins_env, settings
from app.main import create_app

LOCAL = "http://localhost:3000"
SITE = "https://inroad-web.netlify.app"


def origins(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("ALLOWED_ORIGIN", raising=False)
    else:
        monkeypatch.setenv("ALLOWED_ORIGIN", value)
    return _origins_env("ALLOWED_ORIGIN", LOCAL)


def test_unset_or_blank_uses_the_default(monkeypatch):
    assert origins(monkeypatch, None) == (LOCAL,)
    assert origins(monkeypatch, "  ") == (LOCAL,)
    assert origins(monkeypatch, " , ") == (LOCAL,)


def test_a_single_origin_still_works(monkeypatch):
    assert origins(monkeypatch, SITE) == (SITE,)


def test_comma_separated_origins_keep_their_order(monkeypatch):
    assert origins(monkeypatch, f"{SITE}, {LOCAL}") == (SITE, LOCAL)


def test_trailing_slashes_and_repeats_are_dropped(monkeypatch):
    assert origins(monkeypatch, f"{SITE}/,{SITE},{LOCAL}/") == (SITE, LOCAL)


@pytest.mark.parametrize(
    "bad",
    ["*", f"{SITE},*", "inroad-web.netlify.app", f"{SITE}/app", "https://", "ftp://x.example"],
)
def test_values_that_could_never_match_are_refused(monkeypatch, bad):
    with pytest.raises(ValueError, match="ALLOWED_ORIGIN"):
        origins(monkeypatch, bad)


def preflight(client, origin):
    return client.options(
        "/api/research/history",
        headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
    )


def test_every_listed_origin_is_allowed_and_others_are_not(monkeypatch):
    monkeypatch.setattr(settings, "allowed_origins", (SITE, LOCAL))
    client = TestClient(create_app())

    for origin in (SITE, LOCAL):
        response = preflight(client, origin)
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == origin
        assert response.headers["access-control-allow-credentials"] == "true"

    blocked = preflight(client, "https://evil.example")
    assert blocked.status_code == 400
    assert "access-control-allow-origin" not in blocked.headers
