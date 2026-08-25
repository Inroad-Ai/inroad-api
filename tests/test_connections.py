"""Exercised against a real Postgres db_session (see conftest.py), since
this suite mocks httpx rather than the DB. Service functions are called
directly, not through the ASGI layer, matching this suite's convention for
anything that needs a real async SQLAlchemy session."""

from __future__ import annotations

import httpx
import pytest
from cryptography.fernet import Fernet

from app.core.errors import AppError
from app.core.settings import settings
from app.services import connections as connections_service
from tests.helpers import make_user


@pytest.fixture(autouse=True)
def fernet_settings(monkeypatch):
    monkeypatch.setattr(settings, "fernet_key", Fernet.generate_key().decode())


def _client_for(
    handler: httpx.MockTransport | None = None, *, status: int = 200
) -> httpx.AsyncClient:
    def default_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler or default_handler))


async def test_save_connection_persists_the_key_encrypted(db_session):
    user_id = await make_user(db_session, "apollo-user@example.com")

    connection = await connections_service.save_connection(
        db_session,
        user_id=user_id,
        provider="apollo",
        api_key="sk-live-real-key",
        client=_client_for(status=200),
    )

    assert connection.encrypted_api_key != "sk-live-real-key"
    decrypted = await connections_service.get_decrypted_key(
        db_session, user_id=user_id, provider="apollo"
    )
    assert decrypted == "sk-live-real-key"


async def test_save_connection_rejects_an_invalid_key(db_session):
    user_id = await make_user(db_session, "apollo-user@example.com")

    with pytest.raises(AppError) as exc_info:
        await connections_service.save_connection(
            db_session,
            user_id=user_id,
            provider="apollo",
            api_key="sk-bad-key",
            client=_client_for(status=401),
        )

    assert exc_info.value.code == "connection_invalid"
    decrypted = await connections_service.get_decrypted_key(
        db_session, user_id=user_id, provider="apollo"
    )
    assert decrypted is None


async def test_saving_again_replaces_rather_than_duplicates(db_session):
    user_id = await make_user(db_session, "apollo-user@example.com")
    await connections_service.save_connection(
        db_session, user_id=user_id, provider="apollo", api_key="first-key", client=_client_for()
    )

    await connections_service.save_connection(
        db_session, user_id=user_id, provider="apollo", api_key="second-key", client=_client_for()
    )

    connections = await connections_service.list_connection_status(db_session, user_id=user_id)
    assert len(connections) == 1
    decrypted = await connections_service.get_decrypted_key(
        db_session, user_id=user_id, provider="apollo"
    )
    assert decrypted == "second-key"


async def test_delete_connection_then_delete_again_404s(db_session):
    user_id = await make_user(db_session, "apollo-user@example.com")
    await connections_service.save_connection(
        db_session, user_id=user_id, provider="apollo", api_key="a-key", client=_client_for()
    )

    await connections_service.delete_connection(db_session, user_id=user_id, provider="apollo")

    with pytest.raises(AppError) as exc_info:
        await connections_service.delete_connection(db_session, user_id=user_id, provider="apollo")
    assert exc_info.value.code == "connection_not_found"


async def test_list_connection_status_is_scoped_to_the_caller(db_session):
    user_a = await make_user(db_session, "user-a@example.com")
    user_b = await make_user(db_session, "user-b@example.com")
    await connections_service.save_connection(
        db_session, user_id=user_a, provider="apollo", api_key="a-key", client=_client_for()
    )

    connections_for_b = await connections_service.list_connection_status(db_session, user_id=user_b)

    assert connections_for_b == []
