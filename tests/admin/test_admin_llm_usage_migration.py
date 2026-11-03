"""Fresh-database round trip for the Phase 6 LLM usage ledger."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import asyncpg
from alembic.config import Config

from alembic import command
from app.core.settings import settings
from tests.conftest import _ALEMBIC_INI, _admin_dsn, _with_database

_REVISION = "d7e9f0a1b2c3"
_PRIOR_REVISION = "c6d8e0f1a2b3"


def _alembic_config(database_url: str) -> Config:
    config = Config(str(_ALEMBIC_INI))
    config.attributes["configure_url"] = database_url
    return config


async def _has_usage_table(database_url: str) -> bool:
    connection = await asyncpg.connect(
        database_url.replace("postgresql+asyncpg://", "postgresql://")
    )
    try:
        return bool(
            await connection.fetchval(
                """
                SELECT EXISTS (
                    SELECT 1 FROM information_schema.tables
                    WHERE table_schema = 'public' AND table_name = 'llm_usage_events'
                )
                """
            )
        )
    finally:
        await connection.close()


def test_llm_usage_migration_upgrade_downgrade_upgrade_on_fresh_database():
    database_name = f"inroad_llm_usage_migration_{uuid4().hex}"
    database_url = _with_database(settings.database_url, database_name)

    async def create_database() -> None:
        connection = await asyncpg.connect(_admin_dsn())
        try:
            await connection.execute(f'CREATE DATABASE "{database_name}"')
        finally:
            await connection.close()

    async def drop_database() -> None:
        connection = await asyncpg.connect(_admin_dsn())
        try:
            await connection.execute(f'DROP DATABASE IF EXISTS "{database_name}" WITH (FORCE)')
        finally:
            await connection.close()

    asyncio.run(create_database())
    try:
        config = _alembic_config(database_url)
        command.upgrade(config, _REVISION)
        assert asyncio.run(_has_usage_table(database_url))

        command.downgrade(config, _PRIOR_REVISION)
        assert not asyncio.run(_has_usage_table(database_url))

        command.upgrade(config, _REVISION)
        assert asyncio.run(_has_usage_table(database_url))
    finally:
        asyncio.run(drop_database())
