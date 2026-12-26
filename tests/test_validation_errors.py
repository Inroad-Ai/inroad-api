"""A 422 must not echo back what was submitted: on the auth and connections
routes that is a password or a pasted API key."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app


def test_a_validation_error_never_echoes_the_submitted_value():
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/signup", json={"email": "not-an-email", "password": "s3cret-but-short"}
        )

    assert response.status_code == 422
    assert "s3cret-but-short" not in response.text
    assert response.json()["error"]["details"]["errors"]


def test_a_validation_error_says_which_field_and_why():
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/signup", json={"email": "not-an-email", "password": "long-enough-1234"}
        )

    message = response.json()["error"]["message"]
    assert message.startswith("Email: ")
    assert message != "Request validation failed"
