"""Gmail transport, driven over httpx.MockTransport rather than the network.

conftest's autouse sent_emails fixture replaces send_email everywhere else;
these tests deliberately exercise the real one.
"""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.core.settings import settings
from app.services import email as email_service

# Bound at import time, before conftest's autouse fixture swaps the module
# attribute out for the recording fake.
send_email = email_service.send_email


@pytest.fixture(autouse=True)
def gmail_settings(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "client-id")
    monkeypatch.setattr(settings, "google_client_secret", "client-secret")
    monkeypatch.setattr(settings, "gmail_sender_email", "no-reply@inroad.test")
    monkeypatch.setattr(settings, "gmail_refresh_token", "refresh-token")
    email_service.reset_access_token_cache()
    yield
    email_service.reset_access_token_cache()


def _patch_transport(monkeypatch, handler):
    def fake_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(email_service, "_client", fake_client)


def _recording_handler(calls: list[httpx.Request], *, send_status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "an-access-token", "expires_in": 3600})
        return httpx.Response(send_status, json={"id": "sent"})

    return handler


async def test_send_email_posts_the_message_to_gmail(monkeypatch):
    calls: list[httpx.Request] = []
    _patch_transport(monkeypatch, _recording_handler(calls))

    await send_email(
        to="user@example.com", subject="Confirm your email", body="the link"
    )

    send = calls[-1]
    assert str(send.url) == "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
    assert send.headers["Authorization"] == "Bearer an-access-token"

    decoded = base64.urlsafe_b64decode(json.loads(send.content)["raw"]).decode("utf-8")
    assert "To: user@example.com" in decoded
    assert "From: no-reply@inroad.test" in decoded
    assert "Subject: Confirm your email" in decoded
    assert "the link" in decoded


async def test_access_token_is_reused_across_sends(monkeypatch):
    calls: list[httpx.Request] = []
    _patch_transport(monkeypatch, _recording_handler(calls))

    await send_email(to="a@example.com", subject="One", body="x")
    await send_email(to="b@example.com", subject="Two", body="y")

    token_calls = [c for c in calls if c.url.host == "oauth2.googleapis.com"]
    assert len(token_calls) == 1


async def test_send_is_skipped_when_gmail_is_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "gmail_refresh_token", "")
    calls: list[httpx.Request] = []
    _patch_transport(monkeypatch, _recording_handler(calls))

    await send_email(to="user@example.com", subject="Hi", body="x")

    assert calls == []


async def test_a_failing_send_does_not_raise(monkeypatch):
    """Signup and forgot-password must not fail because mail is down."""
    calls: list[httpx.Request] = []
    _patch_transport(monkeypatch, _recording_handler(calls, send_status=500))

    await send_email(to="user@example.com", subject="Hi", body="x")


async def test_an_unreachable_provider_does_not_raise(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    _patch_transport(monkeypatch, handler)

    await send_email(to="user@example.com", subject="Hi", body="x")
