"""Stopping a search the founder no longer wants. This ends the run, keeps what
was found so far and reads nothing more; the run's job, on its next read, tells
sourcing to stop searching (graph/wait_for_search.py)."""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_run as pipeline_run_db
from app.pipelines.founder_customers.db import founder_results as founder_results_db
from app.pipelines.founder_customers.services import live_customers
from app.services.run_stop import SearchStopped, ensure_not_stopped, is_stopped

logger = logging.getLogger(__name__)

__all__ = ["SearchStopped", "ensure_not_stopped", "is_stopped", "stop"]


async def stop(db: AsyncSession, *, user_id: UUID, run_id: UUID) -> bool:
    """False when the run had already ended, which changes nothing."""
    if not await pipeline_run_db.mark_stopped(db, user_id=user_id, run_id=run_id):
        return False
    try:
        found = await live_customers.load_all(run_id)
    except Exception:  # noqa: BLE001 - the run is stopped; only the partial list is lost
        logger.warning("founder live customers not readable on stop", exc_info=True)
        return True
    if found is not None:
        await founder_results_db.save_founder_result(
            db,
            user_id=user_id,
            pipeline_run_id=run_id,
            result=found.model_dump(mode="json"),
        )
        await db.commit()
    return True
