"""Async SQLAlchemy engine and session. Routers get a session via get_db as
a FastAPI dependency; pipeline nodes that need their own session per
concurrent branch use
async_session_factory directly. See core/settings.py for DATABASE_URL."""

from __future__ import annotations

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core import query_stats
from app.core.settings import settings

engine = create_async_engine(settings.database_url, pool_pre_ping=True)
query_stats.install(engine.sync_engine)

async_session_factory = async_sessionmaker(engine, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        yield session
