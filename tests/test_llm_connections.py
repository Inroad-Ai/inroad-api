"""Storing and validating a user's own LLM provider key, reusing the
connections table and service. Same boundary as test_connections.py: a real
Postgres db_session, httpx mocked at the transport, the service called
directly."""

from __future__ import annotations

import httpx
import pytest
from cryptography.fernet import Fernet

from app.core.errors import AppError
from app.core.settings import settings
from app.services.connectors import connections as connections_service
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def fernet_settings(monkeypatch):
    monkeypatch.setattr(settings, "fernet_key", Fernet.generate_key().decode())


def _client_returning(status: int) -> tuple[httpx.AsyncClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


@pytest.mark.parametrize(
    "provider, expected_host",
    [
        ("openai", "api.openai.com"),
        ("groq", "api.groq.com"),
        ("modelscope", "api-inference.modelscope.ai"),
        ("gemini", "generativelanguage.googleapis.com"),
        ("xai", "api.x.ai"),
        ("claude", "api.anthropic.com"),
    ],
)
async def test_a_valid_key_is_validated_against_a_fixed_url_and_stored_encrypted(
    db_session, provider, expected_host
):
    user_id = await make_user(db_session, f"{provider}-user@example.com")
    client, seen = _client_returning(200)

    connection = await connections_service.save_connection(
        db_session, user_id=user_id, provider=provider, api_key="sk-live-key", client=client
    )

    # Validated against the provider's own fixed endpoint, never a
    # user-supplied URL.
    assert seen[0].url.host == expected_host
    assert connection.encrypted_api_key != "sk-live-key"
    decrypted = await connections_service.get_decrypted_key(
        db_session, user_id=user_id, provider=provider
    )
    assert decrypted == "sk-live-key"


# xAI answers a wrong key with 400, everyone else with 401.
@pytest.mark.parametrize("provider, status", [("openai", 401), ("xai", 400), ("claude", 401)])
async def test_a_rejected_key_is_not_stored(db_session, provider, status):
    user_id = await make_user(db_session, f"{provider}-rejected@example.com")
    client, _ = _client_returning(status)

    with pytest.raises(AppError) as exc_info:
        await connections_service.save_connection(
            db_session, user_id=user_id, provider=provider, api_key="sk-bad", client=client
        )

    assert exc_info.value.code == "connection_invalid"
    assert (
        await connections_service.get_decrypted_key(db_session, user_id=user_id, provider=provider)
        is None
    )


async def test_one_users_key_is_never_visible_to_another(db_session):
    user_a = await make_user(db_session, "a@example.com")
    user_b = await make_user(db_session, "b@example.com")
    client, _ = _client_returning(200)
    await connections_service.save_connection(
        db_session, user_id=user_a, provider="openai", api_key="sk-a", client=client
    )

    assert (
        await connections_service.get_decrypted_key(db_session, user_id=user_b, provider="openai")
        is None
    )
    assert await connections_service.list_connection_status(db_session, user_id=user_b) == []


async def test_mark_connection_invalid_flips_status(db_session):
    user_id = await make_user(db_session, "openai-user@example.com")
    client, _ = _client_returning(200)
    await connections_service.save_connection(
        db_session, user_id=user_id, provider="openai", api_key="sk-live", client=client
    )

    await connections_service.mark_connection_invalid(
        db_session, user_id=user_id, provider="openai"
    )

    [connection] = await connections_service.list_connection_status(db_session, user_id=user_id)
    assert connection.status == "invalid"
    # An invalid connection no longer hands its key to the resolver.
    assert (
        await connections_service.get_decrypted_key(db_session, user_id=user_id, provider="openai")
        is None
    )


@pytest.mark.parametrize("provider", ["openai", "groq", "modelscope", "gemini", "xai", "claude"])
async def test_a_rate_limited_key_is_reported_as_rate_limited_not_rejected(db_session, provider):
    user_id = await make_user(db_session, f"{provider}-429@example.com")
    client, _ = _client_returning(429)

    with pytest.raises(AppError) as exc_info:
        await connections_service.save_connection(
            db_session, user_id=user_id, provider=provider, api_key="sk-live-key", client=client
        )

    assert exc_info.value.code == "connection_rate_limited"
    assert exc_info.value.status_code == 429
    assert await connections_service.list_connection_status(db_session, user_id=user_id) == []


async def test_a_gemini_key_is_sent_in_a_header_never_the_url(db_session):
    user_id = await make_user(db_session, "gemini-header@example.com")
    client, seen = _client_returning(200)

    await connections_service.save_connection(
        db_session, user_id=user_id, provider="gemini", api_key="AIza-secret", client=client
    )

    assert "AIza-secret" not in str(seen[0].url)
    assert seen[0].headers["x-goog-api-key"] == "AIza-secret"
