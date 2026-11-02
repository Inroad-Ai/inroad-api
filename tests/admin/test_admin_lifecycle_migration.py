"""Fresh-database round trip for the Phase 5 lifecycle job table."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import asyncpg
from alembic.config import Config

from alembic import command
from app.core.settings import settings
from tests.conftest import _ALEMBIC_INI, _admin_dsn, _with_database


def _config(database_url: str) -> Config:
    config = Config(str(_ALEMBIC_INI))
    config.attributes["configure_url"] = database_url
    return config


async def _table_exists(database_url: str) -> bool:
    connection = await asyncpg.connect(
        database_url.replace("postgresql+asyncpg://", "postgresql://")
    )
    try:
        return bool(await connection.fetchval("SELECT to_regclass('public.admin_jobs')"))
    finally:
        await connection.close()


def test_admin_jobs_migrations_upgrade_downgrade_upgrade_on_fresh_database():
    database_name = f"inroad_admin_jobs_migration_{uuid4().hex}"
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
        config = _config(database_url)
        command.upgrade(config, "head")
        assert asyncio.run(_table_exists(database_url))
        command.downgrade(config, "base")
        assert not asyncio.run(_table_exists(database_url))
        command.upgrade(config, "head")
        assert asyncio.run(_table_exists(database_url))
    finally:
        asyncio.run(drop_database())
