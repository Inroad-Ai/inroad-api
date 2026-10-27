"""arq job for outreach drafting. Thin: claims the pipeline_runs row, runs
the drafting service, records the saved drafts on a pipeline step - the
drafting logic itself lives one layer down in services/outreach.py."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from app.core.errors import AppError
from app.core.llm.provider import get_llm_provider
from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.db.session import async_session_factory
from app.services import outreach as outreach_service

logger = logging.getLogger(__name__)

_STEP_NAME = "draft_outreach"


def _failure_text(exc: Exception) -> str:
    # An AppError's code is what the frontend maps to a message (a missing
    # dossier reads differently from a model error), so keep the code rather
    # than the generic class name a bare str() would record.
    if isinstance(exc, AppError):
        return exc.code
    return f"{type(exc).__name__}: {exc}"


async def draft_outreach_job(
    ctx: dict[str, Any], run_id: str, user_id: str, person_id: str, sequence_index: int
) -> None:
    """Takes the pipeline_runs id the router already created, so an arq retry
    of this exact job no-ops against the same row instead of drafting (and
    billing) twice - see claim_run."""
    async with async_session_factory() as db:
        claimed = await pipeline_run_db.claim_run(db, run_id=UUID(run_id))
        if not claimed:
            return

        try:
            step = await pipeline_step_db.start_step(
                db, pipeline_run_id=UUID(run_id), step_name=_STEP_NAME
            )
            drafts = await outreach_service.draft_outreach(
                db,
                user_id=UUID(user_id),
                person_id=UUID(person_id),
                provider=get_llm_provider(),
                sequence_index=sequence_index,
            )
            await pipeline_step_db.finish_step(
                db,
                step_id=step.id,
                status="succeeded",
                output={
                    "sequence_index": sequence_index,
                    "draft_ids": [str(draft.id) for draft in drafts],
                },
            )
        except Exception as exc:  # noqa: BLE001 - recorded on the run, then re-raised
            logger.exception("draft_outreach_job failed for run %s", run_id)
            # A failed flush can leave this session's transaction unusable, so
            # record the failure through a fresh session the way the match job
            # does, rather than depending on the poisoned one recovering.
            async with async_session_factory() as failure_db:
                await pipeline_run_db.mark_finished(
                    failure_db, run_id=UUID(run_id), status="failed", error=_failure_text(exc)
                )
            raise
        else:
            await pipeline_run_db.mark_finished(db, run_id=UUID(run_id), status="completed")
