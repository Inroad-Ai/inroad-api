"""The admin migration on a fresh database: up, down one step, and up again."""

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


_REVISION = "ad31c0f5e7b2"
_TABLES = {
    "admin_users",
    "admin_sessions",
    "admin_login_codes",
    "admin_audit_events",
    "admin_operations",
    "admin_exports",
    "admin_outreach_pauses",
    "job_runs",
}
_INDEXES = {"ix_users_created_at", "ix_pipeline_runs_created_at"}
_MADE = _TABLES | _INDEXES


async def _made(database_url: str) -> set[str]:
    connection = await asyncpg.connect(
        database_url.replace("postgresql+asyncpg://", "postgresql://")
    )
    try:
        return {
            row["name"]
            for row in await connection.fetch(
                "SELECT tablename AS name FROM pg_tables WHERE schemaname = 'public' "
                "UNION SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
            )
        } & _MADE
    finally:
        await connection.close()


def test_admin_migration_up_down_up_on_a_fresh_database():
    database_name = f"inroad_admin_migration_{uuid4().hex}"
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
        command.upgrade(config, _REVISION)
        assert asyncio.run(_made(database_url)) == _MADE
        command.downgrade(config, f"{_REVISION}-1")
        assert not asyncio.run(_made(database_url))
        command.upgrade(config, _REVISION)
        assert asyncio.run(_made(database_url)) == _MADE
    finally:
        asyncio.run(drop_database())
