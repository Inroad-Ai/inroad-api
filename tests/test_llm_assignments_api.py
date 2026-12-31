"""Per-user LLM assignments: the service CRUD, the rule that an assignment
points only at a connected provider, user isolation, and the migration up
and down. Real Postgres db_session, service called directly."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import httpx
import pytest
import sqlalchemy as sa
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from alembic import command
from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.settings import settings
from app.db import llm_assignments as llm_assignments_db
from app.main import app
from app.services import llm_assignments as llm_assignments_service
from app.services.connectors import connections as connections_service
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio

_ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
_PREVIOUS_REVISION = "8c2f6d4b1e57"
_BEFORE_LUNA_REVISION = "d7b3f09a4c18"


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
            model="gpt-6-luna",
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
        model="gpt-6-luna",
    )
    assert created.provider == "openai"
    assert created.model == "gpt-6-luna"

    # Re-setting the same purpose updates in place, not a second row.
    await _connect(db_session, user_id, "groq")
    updated = await llm_assignments_service.set_assignment(
        db_session, user_id=user_id, purpose="outreach_draft", provider="groq", model=None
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


@pytest.mark.parametrize("model", ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini"])
async def test_a_retired_openai_model_cannot_be_chosen(db_session, model):
    user_id = await make_user(db_session, "u@example.com")
    await _connect(db_session, user_id, "openai")

    with pytest.raises(AppError) as exc_info:
        await llm_assignments_service.set_assignment(
            db_session, user_id=user_id, purpose="outreach_draft", provider="openai", model=model
        )

    assert exc_info.value.code == "llm_model_not_supported"
    assert exc_info.value.status_code == 422
    assert await llm_assignments_service.list_assignments(db_session, user_id=user_id) == []


async def test_a_model_outside_the_list_cannot_be_chosen_for_other_providers(
    db_session, monkeypatch
):
    monkeypatch.setattr(settings, "groq_model", "platform-groq-model")
    user_id = await make_user(db_session, "u@example.com")
    await _connect(db_session, user_id, "groq")

    with pytest.raises(AppError) as exc_info:
        await llm_assignments_service.set_assignment(
            db_session, user_id=user_id, purpose="outreach_draft", provider="groq", model="other"
        )

    assert exc_info.value.code == "llm_model_not_supported"


async def test_the_models_list_offers_only_working_models(monkeypatch):
    monkeypatch.setattr(settings, "groq_model", "platform-groq-model")
    app.dependency_overrides[require_user_id] = lambda: uuid.uuid4()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/api/settings/llm/models")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    providers = {item["provider"]: item for item in response.json()["providers"]}
    assert providers["openai"] == {
        "provider": "openai",
        "models": ["gpt-6-luna"],
        "default": "gpt-6-luna",
    }
    assert providers["groq"]["models"] == ["platform-groq-model"]
    assert set(providers) == {"openai", "groq", "modelscope", "gemini", "xai", "claude"}


async def test_the_migration_moves_saved_openai_choices_to_luna(test_database_url):
    config = Config(str(_ALEMBIC_INI))
    config.attributes["configure_url"] = test_database_url
    engine = create_async_engine(test_database_url)
    user_id = None
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            user_id = await make_user(session, f"{uuid.uuid4().hex}@example.com")
            for purpose, provider, model in (
                ("outreach_draft", "openai", "gpt-4o-mini"),
                ("agent_reader", "groq", "openai/gpt-oss-20b"),
            ):
                await llm_assignments_db.upsert_assignment(
                    session, user_id=user_id, purpose=purpose, provider=provider, model=model
                )
            await session.commit()

        await asyncio.to_thread(command.downgrade, config, _BEFORE_LUNA_REVISION)
        await asyncio.to_thread(command.upgrade, config, "head")

        async with engine.connect() as connection:
            rows = await connection.execute(
                sa.text("SELECT provider, model FROM llm_assignments WHERE user_id = :user"),
                {"user": user_id},
            )
            models = dict(rows.all())
        assert models == {"openai": "gpt-6-luna", "groq": "openai/gpt-oss-20b"}
    finally:
        if user_id is not None:
            async with engine.begin() as connection:
                await connection.execute(
                    sa.text("DELETE FROM users WHERE id = :user"), {"user": user_id}
                )
        await engine.dispose()


async def test_clear_then_clear_again_404s(db_session):
    user_id = await make_user(db_session, "u@example.com")
    await _connect(db_session, user_id, "openai")
    await llm_assignments_service.set_assignment(
        db_session,
        user_id=user_id,
        purpose="outreach_draft",
        provider="openai",
        model="gpt-6-luna",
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
        db_session, user_id=user_a, purpose="outreach_draft", provider="openai", model="gpt-6-luna"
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

    await asyncio.to_thread(command.upgrade, config, "head")
    assert await _has_table() is True
