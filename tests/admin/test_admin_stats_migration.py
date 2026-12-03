"""A fresh-database round trip for the Phase 2 statistics indexes."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import asyncpg
from alembic.config import Config

from alembic import command
from app.core.settings import settings
from tests.conftest import _ALEMBIC_INI, _admin_dsn, _with_database

_STATS_REVISION = "e2b4c6d8f0a1"
_PRIOR_REVISION = "c6a1d4e9f0b2"
_INDEXES = {
    "ix_users_created_at",
    "ix_research_runs_created_at",
    "ix_pipeline_runs_finished_at",
    "ix_outreach_drafts_sent_at",
}


def _alembic_config(database_url: str) -> Config:
    config = Config(str(_ALEMBIC_INI))
    config.attributes["configure_url"] = database_url
    return config


async def _index_names(database_url: str) -> set[str]:
    connection = await asyncpg.connect(
        database_url.replace("postgresql+asyncpg://", "postgresql://")
    )
    try:
        return {
            row["indexname"]
            for row in await connection.fetch(
                "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'"
            )
        }
    finally:
        await connection.close()


def test_statistics_index_migration_up_down_up_on_a_fresh_database():
    """Prove the isolated Phase 2 migration can be safely reversed and reapplied."""
    database_name = f"inroad_stats_migration_{uuid4().hex}"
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
        command.upgrade(config, _STATS_REVISION)
        assert asyncio.run(_index_names(database_url)) >= _INDEXES

        command.downgrade(config, _PRIOR_REVISION)
        assert not (_INDEXES & asyncio.run(_index_names(database_url)))

        command.upgrade(config, _STATS_REVISION)
        assert asyncio.run(_index_names(database_url)) >= _INDEXES
    finally:
        asyncio.run(drop_database())
