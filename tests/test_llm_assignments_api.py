"""Per-user LLM assignments: the service CRUD, the rule that an assignment
points only at a connected provider, user isolation, and the migration up
and down. Real Postgres db_session, service called directly."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.core.errors import AppError
from app.core.settings import settings
from app.services import llm_assignments as llm_assignments_service
from app.services.connectors import connections as connections_service
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio

_ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
_ASSIGNMENTS_REVISION = "b4f1a2c7d9e0"
_PREVIOUS_REVISION = "8c2f6d4b1e57"


@pytest.fixture(autouse=True)
def fernet_settings(monkeypatch):
    monkeypatch.setattr(settings, "fernet_key", Fernet.generate_key().decode())


def _ok_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200)))


async def _connect(db_session, user_id, provider: str = "openai") -> None:
    await connections_service.save_connection(
        db_session, user_id=user_id, provider=provider, api_key="sk-live", client=_ok_client()
    )


async def test_assigning_an_unconnected_provider_is_rejected(db_session):
    user_id = await make_user(db_session, "u@example.com")

    with pytest.raises(AppError) as exc_info:
        await llm_assignments_service.set_assignment(
            db_session,
            user_id=user_id,
            purpose="outreach_draft",
            provider="openai",
            model="gpt-4o-mini",
        )

    assert exc_info.value.code == "provider_not_connected"
    assert await llm_assignments_service.list_assignments(db_session, user_id=user_id) == []


async def test_set_then_list_then_update(db_session):
    user_id = await make_user(db_session, "u@example.com")
    await _connect(db_session, user_id, "openai")

    created = await llm_assignments_service.set_assignment(
        db_session,
        user_id=user_id,
        purpose="outreach_draft",
        provider="openai",
        model="gpt-4o-mini",
    )
    assert created.provider == "openai"
    assert created.model == "gpt-4o-mini"

    # Re-setting the same purpose updates in place, not a second row.
    await _connect(db_session, user_id, "groq")
    updated = await llm_assignments_service.set_assignment(
        db_session, user_id=user_id, purpose="outreach_draft", provider="groq", model="gpt-oss-20b"
    )
    assert updated.provider == "groq"
    assignments = await llm_assignments_service.list_assignments(db_session, user_id=user_id)
    assert len(assignments) == 1


async def test_an_omitted_model_defaults_to_the_platform_model_for_that_provider(
    db_session, monkeypatch
):
    monkeypatch.setattr(settings, "groq_model", "platform-groq-model")
    user_id = await make_user(db_session, "u@example.com")
    await _connect(db_session, user_id, "groq")

    assignment = await llm_assignments_service.set_assignment(
        db_session, user_id=user_id, purpose="outreach_draft", provider="groq", model=None
    )

    assert assignment.model == "platform-groq-model"


async def test_clear_then_clear_again_404s(db_session):
    user_id = await make_user(db_session, "u@example.com")
    await _connect(db_session, user_id, "openai")
    await llm_assignments_service.set_assignment(
        db_session,
        user_id=user_id,
        purpose="outreach_draft",
        provider="openai",
        model="gpt-4o-mini",
    )

    await llm_assignments_service.clear_assignment(
        db_session, user_id=user_id, purpose="outreach_draft"
    )

    with pytest.raises(AppError) as exc_info:
        await llm_assignments_service.clear_assignment(
            db_session, user_id=user_id, purpose="outreach_draft"
        )
    assert exc_info.value.code == "assignment_not_found"


async def test_assignments_are_scoped_to_the_caller(db_session):
    user_a = await make_user(db_session, "a@example.com")
    user_b = await make_user(db_session, "b@example.com")
    await _connect(db_session, user_a, "openai")
    await llm_assignments_service.set_assignment(
        db_session, user_id=user_a, purpose="outreach_draft", provider="openai", model="gpt-4o-mini"
    )

    assert await llm_assignments_service.list_assignments(db_session, user_id=user_b) == []
    # User B cannot clear user A's assignment.
    with pytest.raises(AppError):
        await llm_assignments_service.clear_assignment(
            db_session, user_id=user_b, purpose="outreach_draft"
        )
    assert len(await llm_assignments_service.list_assignments(db_session, user_id=user_a)) == 1


async def test_migration_down_and_up(test_database_url):
    """The table exists at head, drops on downgrade, and comes back on the
    next upgrade. Left at head so the rest of the suite is unaffected."""
    config = Config(str(_ALEMBIC_INI))
    config.attributes["configure_url"] = test_database_url

    async def _has_table() -> bool:
        engine = create_async_engine(test_database_url)
        try:
            async with engine.connect() as connection:
                return await connection.run_sync(
                    lambda sync_conn: sa.inspect(sync_conn).has_table("llm_assignments")
                )
        finally:
            await engine.dispose()

    assert await _has_table() is True

    # alembic's env.py calls asyncio.run, so the commands run in a worker
    # thread to avoid nesting event loops inside this async test.
    await asyncio.to_thread(command.downgrade, config, _PREVIOUS_REVISION)
    assert await _has_table() is False

    await asyncio.to_thread(command.upgrade, config, _ASSIGNMENTS_REVISION)
    assert await _has_table() is True
