import asyncio
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command

_ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
_PREVIOUS_REVISION = "d8b3f5a21c69"
_USER_TABLES = ("onboarding_drafts", "goals")


async def _inspect(url: str, check):
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            return await connection.run_sync(lambda conn: check(sa.inspect(conn)))
    finally:
        await engine.dispose()


def _columns(inspector, table: str) -> dict[str, bool]:
    return {c["name"]: c["nullable"] for c in inspector.get_columns(table)}


@pytest.mark.parametrize("table", _USER_TABLES)
async def test_user_tables_require_user_id(test_database_url, table):
    columns = await _inspect(test_database_url, lambda i: _columns(i, table))
    assert columns["user_id"] is False


async def test_profile_phone_is_optional(test_database_url):
    columns = await _inspect(test_database_url, lambda i: _columns(i, "profiles"))
    assert columns["phone"] is True


async def test_migrations_down_and_up(test_database_url):
    config = Config(str(_ALEMBIC_INI))
    config.attributes["configure_url"] = test_database_url

    def tables(inspector):
        return {t for t in _USER_TABLES if inspector.has_table(t)}

    assert await _inspect(test_database_url, tables) == set(_USER_TABLES)

    await asyncio.to_thread(command.downgrade, config, _PREVIOUS_REVISION)
    assert await _inspect(test_database_url, tables) == set()
    profile = await _inspect(test_database_url, lambda i: _columns(i, "profiles"))
    assert profile["phone"] is False

    await asyncio.to_thread(command.upgrade, config, "head")
    assert await _inspect(test_database_url, tables) == set(_USER_TABLES)
