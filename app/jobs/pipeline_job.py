"""The lifecycle every pipeline_runs job shares: claim the run, do the work,
record how it ended. A job module supplies only the work."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.db.session import async_session_factory

logger = logging.getLogger(__name__)

_INTERNAL_ERROR_CODE = "internal_error"
_INTERNAL_ERROR_MESSAGE = "Something went wrong on our side. Try again in a moment."


def failure_of(exc: Exception) -> tuple[str, str]:
    """(code, message) to record on a failed run. A 4xx AppError's message is
    written for the user (a rejected key, missing research). A 5xx one is our
    side and its message is for operators ("GEMINI_API_KEY is not set"), so it
    keeps its code but shows the generic message, as anything else does."""
    if isinstance(exc, AppError):
        return exc.code, exc.message if exc.status_code < 500 else _INTERNAL_ERROR_MESSAGE
    return _INTERNAL_ERROR_CODE, _INTERNAL_ERROR_MESSAGE


# Returned by a job's work when it handed the run to inroad-agents: the run
# stays `running` and agents finishes it through /internal/v1/runs/{id}/finish.
HANDED_OFF = object()


async def run_pipeline_job(
    job_name: str, run_id: UUID, work: Callable[[AsyncSession], Awaitable[object]]
) -> None:
    """Takes the pipeline_runs id the router already created, so an arq retry
    of the same job finds the run claimed and does nothing (see claim_run)."""
    async with async_session_factory() as db:
        if not await pipeline_run_db.claim_run(db, run_id=run_id):
            return

        try:
            outcome = await work(db)
        except Exception as exc:  # noqa: BLE001 - recorded on the run, then re-raised
            logger.exception("%s failed for run %s", job_name, run_id)
            code, message = failure_of(exc)
            # A failed flush can leave the work's session unusable, and writing
            # through it would mask the real error and leave the run stuck in
            # "running". A fresh session records the failure cleanly.
            async with async_session_factory() as failure_db:
                await pipeline_run_db.mark_finished(
                    failure_db, run_id=run_id, status="failed", error=message, error_code=code
                )
            raise

        if outcome is HANDED_OFF:
            return
        await pipeline_run_db.mark_finished(db, run_id=run_id, status="completed")
