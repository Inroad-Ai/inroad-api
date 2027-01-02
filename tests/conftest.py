"""Shared fixtures.

The cache and history are process-wide singletons, which is fine in a server
and poison in a test suite: without this reset, the second test to research
"acme.com" would silently get the first test's cached dossier back and assert
against stale data.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from alembic import command
from app.core.settings import settings as pg_settings
from app.db.cache import cache, restricted_cache
from app.db.history import history
from app.schemas.dossier import PeopleResult
from app.services import email as email_service
from app.services import outreach_scheduling
from app.services import research as research_service
from app.services.connectors import enrichment as enrichment_service
from app.services.connectors.gmail_api import GmailSend
from tests import goal_defaults  # noqa: F401


@pytest.fixture(autouse=True)
def reset_state():
    """Give every test an empty cache and history, before and after."""
    cache.clear()
    restricted_cache.clear()
    enrichment_service._misses.clear()
    history.clear()
    yield
    cache.clear()
    restricted_cache.clear()
    enrichment_service._misses.clear()
    history.clear()


@pytest.fixture(autouse=True)
def optional_features_off(monkeypatch):
    """A developer's .env may turn these on; tests start from the defaults."""
    monkeypatch.setattr(pg_settings, "job_seeker_readiness_enabled", False)
    monkeypatch.setattr(pg_settings, "job_seeker_evidence_enabled", False)
    monkeypatch.setattr(pg_settings, "profile_name_search_enabled", False)
    monkeypatch.setattr(pg_settings, "billing_enabled", False)
    monkeypatch.setattr(pg_settings, "polar_access_token", SecretStr(""))


class MemoryCounterStore:
    """Stands in for Redis so request limits never carry over between tests
    or test runs. Windows never expire here; tests that need expiry set it."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.ttl: dict[str, int] = {}

    async def increment(self, key: str, window_seconds: int) -> tuple[int, int]:
        self.counts[key] = self.counts.get(key, 0) + 1
        self.ttl.setdefault(key, window_seconds)
        return self.counts[key], self.ttl[key]

    async def peek(self, keys: list[str]) -> list[tuple[int, int]]:
        return [(self.counts.get(key, 0), self.ttl.get(key, 0)) for key in keys]


@pytest.fixture(autouse=True)
def rate_limit_store(monkeypatch) -> MemoryCounterStore:
    from app.core import rate_limit

    memory = MemoryCounterStore()
    monkeypatch.setattr(rate_limit, "store", memory)
    return memory


@pytest.fixture(autouse=True)
def sent_emails(monkeypatch) -> list[dict[str, str]]:
    """Autouse so no test can reach the real Gmail API, and requestable by
    name by the tests that assert on what was sent."""
    outbox: list[dict[str, str]] = []

    async def fake_send_email(*, to: str, subject: str, body: str) -> None:
        outbox.append({"to": to, "subject": subject, "body": body})

    monkeypatch.setattr(email_service, "send_email", fake_send_email)
    return outbox


_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1", None})


@pytest.fixture(autouse=True)
def no_paid_providers(monkeypatch):
    """Whatever the developer's .env holds, no test gets a real provider key,
    a real sourcing URL, or a public DNS lookup. A forgotten mock then fails
    loudly instead of calling (and billing) Olostep, an LLM, Apollo or Hunter.
    Loopback stays reachable for the test Postgres and Redis."""
    import ipaddress
    import socket

    from app.core import config as research_config

    for name in (
        "openai_api_key",
        "gemini_api_key",
        "claude_api_key",
        "modelscope_api_key",
        "groq_api_key",
        "xai_api_key",
        "apollo_client_secret",
        "google_client_secret",
        "gmail_refresh_token",
        "github_token",
        "gravatar_api_key",
        "tavily_api_key",
    ):
        monkeypatch.setattr(pg_settings, name, "")
    monkeypatch.setattr(pg_settings, "sourcing_base_url", "")
    # The funding window is cached in-process: no test inherits another's.
    from app.services import company_funding

    company_funding.clear_cache()
    monkeypatch.setattr(pg_settings, "intelligence_base_url", "")
    # No test hands a run to inroad-agents unless it turns this on itself.
    monkeypatch.setattr(pg_settings, "agents_enabled", False)
    monkeypatch.setattr(pg_settings, "agents_base_url", "")
    # The shared object, not the module attribute: modules hold a reference.
    monkeypatch.setattr(research_config.settings, "olostep_api_key", "")

    real = socket.getaddrinfo

    def guarded(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name not in _LOOPBACK:
            try:
                ipaddress.ip_address(str(name).strip("[]"))
            except ValueError:
                raise OSError(f"tests may not resolve {name!r}: mock the provider") from None
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", guarded)

    # An IP literal skips DNS, so connections are checked too.
    def _check_address(address):
        if isinstance(address, tuple) and address:
            ip = ipaddress.ip_address(str(address[0]).split("%")[0])
            if not ip.is_loopback:
                raise OSError(f"tests may not connect to {address[0]!r}: mock the provider")

    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def guarded_connect(self, address):
        _check_address(address)
        return real_connect(self, address)

    def guarded_connect_ex(self, address):
        _check_address(address)
        return real_connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)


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


@pytest.fixture(autouse=True)
def no_ai_chips(monkeypatch):
    """AI chips off by default: no model call, no Redis. Their own tests
    patch ai_chips.get_llm_provider and get_arq_pool."""
    from app.core.llm.base import LLMError
    from app.services import ai_chips

    def unavailable():
        raise LLMError("no model in tests")

    def no_redis():
        raise RuntimeError("no redis in tests")

    monkeypatch.setattr(ai_chips, "get_llm_provider", unavailable)
    monkeypatch.setattr(ai_chips, "get_arq_pool", no_redis)
    ai_chips._local.clear()
    yield
    ai_chips._local.clear()


# --- Real Postgres fixtures for the native auth stack (users, refresh_tokens) ---
#
# Everything else in this suite mocks httpx, since the rest of the app talks
# to Postgres through PostgREST over HTTP. The auth stack talks to Postgres
# directly through SQLAlchemy, so there's no HTTP boundary to mock: these
# tests run against a real, dedicated test database instead, migrated by
# the same Alembic revisions that build the dev database, and each test runs
# inside a transaction that's rolled back afterward so nothing persists.

_TEST_DB_NAME = os.environ.get("API_TEST_DB_NAME", "inroad_test")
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


@pytest.fixture
def mail(monkeypatch) -> list[str]:
    """A connected Gmail that records who it was asked to send to."""
    sent: list[str] = []

    async def token(db, *, user_id, provider):
        return "token"

    async def send(access_token, *, to, subject, body, thread_id=None):
        sent.append(to)
        return GmailSend(message_id=f"m{len(sent)}", thread_id=f"t{len(sent)}")

    gmail = outreach_scheduling.outreach_gmail
    monkeypatch.setattr(gmail.connections_service, "get_valid_oauth_access_token", token)
    monkeypatch.setattr(gmail.gmail_api, "send_message", send)
    return sent
