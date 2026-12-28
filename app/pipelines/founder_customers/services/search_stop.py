"""Stopping a search the founder no longer wants. This ends the run, keeps what
was found so far and reads nothing more; the run's job, on its next read, tells
sourcing to stop searching (graph/wait_for_search.py)."""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.founder_customers.db import founder_results as founder_results_db
from app.pipelines.founder_customers.db import founder_search_settings as settings_db
from app.pipelines.founder_customers.schemas.founder import FounderResultBody
from app.pipelines.founder_customers.services import live_customers

logger = logging.getLogger(__name__)


class SearchStopped(Exception):
    """The founder stopped this run: its job ends without touching it."""


async def is_stopped(db: AsyncSession, run_id: UUID) -> bool:
    return await settings_db.is_stopped(db, run_id=run_id)


async def ensure_not_stopped(db: AsyncSession, run_id: UUID) -> None:
    if await is_stopped(db, run_id):
        raise SearchStopped()


async def stop(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> bool:
    """False when the run had already ended, which changes nothing."""
    if not await settings_db.mark_stopped(db, user_id=user_id, run_id=run_id):
        return False
    try:
        customers = await live_customers.load(run_id)
    except Exception:  # noqa: BLE001 - the run is stopped; only the partial list is lost
        logger.warning("founder live customers not readable on stop", exc_info=True)
        return True
    if customers:
        await founder_results_db.save_founder_result(
            db,
            user_id=user_id,
            pipeline_run_id=run_id,
            result=FounderResultBody(customers=customers).model_dump(mode="json"),
        )
        await db.commit()
    return True
