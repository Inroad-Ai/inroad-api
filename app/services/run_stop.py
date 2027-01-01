"""Stopping a search the person no longer wants. Ending the run keeps what it
found; its job sees that on its next check and ends without touching the row."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_run as pipeline_run_db


class SearchStopped(Exception):
    """The person stopped this run: its job ends without touching it."""


async def is_stopped(db: AsyncSession, run_id: UUID) -> bool:
    return await pipeline_run_db.is_stopped(db, run_id=run_id)


async def ensure_not_stopped(db: AsyncSession, run_id: UUID) -> None:
    if await is_stopped(db, run_id):
        raise SearchStopped()
