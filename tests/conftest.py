"""Shared fixtures.

The cache and history are process-wide singletons, which is fine in a server
and poison in a test suite: without this reset, the second test to research
"acme.com" would silently get the first test's cached dossier back and assert
against stale data.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from alembic import command
from app.core.settings import settings as pg_settings
from app.db.cache import cache
from app.db.history import history
from app.schemas.dossier import PeopleResult
from app.services import email as email_service
from app.services import research as research_service


@pytest.fixture(autouse=True)
def reset_state():
    """Give every test an empty cache and history, before and after."""
    cache.clear()
    history.clear()
    yield
    cache.clear()
    history.clear()


@pytest.fixture(autouse=True)
def sent_emails(monkeypatch) -> list[dict[str, str]]:
    """Autouse so no test can reach the real Gmail API, and requestable by
    name by the tests that assert on what was sent."""
    outbox: list[dict[str, str]] = []

    async def fake_send_email(*, to: str, subject: str, body: str) -> None:
        outbox.append({"to": to, "subject": subject, "body": body})

    monkeypatch.setattr(email_service, "send_email", fake_send_email)
    return outbox


@pytest.fixture(autouse=True)
def no_live_people_lookup(monkeypatch):
    """Autouse so no test can reach the real network or the live Olostep API
    just because it passed run_research() a provider - the people step runs
    whenever one is given, same as sent_emails guards against a real Gmail
    call. A test that actually exercises this step monkeypatches
    research.find_company_people itself afterward, which overrides this."""

    async def fake_find_company_people(*args, **kwargs):
        return PeopleResult()

    monkeypatch.setattr(research_service, "find_company_people", fake_find_company_people)


# --- Real Postgres fixtures for the native auth stack (users, refresh_tokens) ---
#
# Everything else in this suite mocks httpx, since the rest of the app talks
# to Postgres through PostgREST over HTTP. The auth stack talks to Postgres
# directly through SQLAlchemy, so there's no HTTP boundary to mock: these
# tests run against a real, dedicated test database instead, migrated by
# the same Alembic revisions that build the dev database, and each test runs
# inside a transaction that's rolled back afterward so nothing persists.

_TEST_DB_NAME = "inroad_test"
_ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


def _with_database(url: str, dbname: str) -> str:
    base, _, _ = url.rpartition("/")
    return f"{base}/{dbname}"


def _admin_dsn() -> str:
    # asyncpg wants a plain postgresql:// DSN, not SQLAlchemy's +asyncpg one.
    return _with_database(pg_settings.database_url, "postgres").replace(
        "postgresql+asyncpg://", "postgresql://"
    )


async def _ensure_test_database() -> None:
    conn = await asyncpg.connect(_admin_dsn())
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", _TEST_DB_NAME)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{_TEST_DB_NAME}"')
    finally:
        await conn.close()


def _migrate_test_database(test_db_url: str) -> None:
    config = Config(str(_ALEMBIC_INI))
    config.attributes["configure_url"] = test_db_url
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
def test_database_url() -> str:
    """Session-scoped: the test database is created and migrated once, not
    once per test. Doesn't hand out an engine, just the URL: pytest-asyncio
    gives each test function its own event loop by default, and an asyncpg
    connection pool built on one loop breaks when a later test's loop tries
    to use it, so the engine itself has to be built fresh per test."""
    asyncio.run(_ensure_test_database())
    test_db_url = _with_database(pg_settings.database_url, _TEST_DB_NAME)
    _migrate_test_database(test_db_url)
    return test_db_url


@pytest_asyncio.fixture
async def db_session(test_database_url: str) -> AsyncGenerator[AsyncSession, None]:
    """One real transaction per test, rolled back after, so nothing a test
    writes outlives it. Passed straight to the service layer under test,
    not through the HTTP/ASGI layer: routing an async SQLAlchemy session
    through httpx's ASGI transport hits real cross-task connection-sharing
    issues with asyncpg, calling the service directly sidesteps that."""
    engine = create_async_engine(test_database_url)
    try:
        async with engine.connect() as connection:
            await connection.begin()
            session = AsyncSession(
                bind=connection,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )
            try:
                yield session
            finally:
                await session.close()
                await connection.rollback()
    finally:
        await engine.dispose()
