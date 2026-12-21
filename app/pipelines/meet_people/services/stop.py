"""Stopping a running search. The request is kept in the run's params, and the
job asks before each step that costs something. "keep" scores and saves who was
found; "discard" removes what this search added."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_run as pipeline_run_db

Mode = Literal["keep", "discard"]
KEPT_NOTE = "You stopped this search early. The people found by then were kept."
DISCARDED_NOTE = "You stopped this search and discarded what it found."


async def mode(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> Mode | None:
    """Read fresh each time: the person can press Stop at any moment."""
    value = await pipeline_run_db.get_param(db, user_id=user_id, run_id=run_id, key="stop")
    return value if value in ("keep", "discard") else None
