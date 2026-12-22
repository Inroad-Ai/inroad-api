"""arq job for outreach drafting. Thin: the shared lifecycle in
pipeline_job.py claims and finishes the run, services/outreach.py drafts.
The provider is resolved here, per user, so a user's own key is used on the
worker exactly as it would be in a request."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_run as pipeline_run_db
from app.db import pipeline_step as pipeline_step_db
from app.jobs.pipeline_job import HANDED_OFF, run_pipeline_job
from app.outreach_auto import service as auto_send
from app.services import agent_handoff, llm_resolver
from app.services import outreach as outreach_service

logger = logging.getLogger(__name__)


async def _consider_automatic_send(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID
) -> None:
    """The drafts are saved either way, so a failure here is logged and not
    allowed to fail the draft run."""
    try:
        await auto_send.consider_first_message(
            db, user_id=user_id, goal_id=goal_id, person_id=person_id
        )
    except Exception:
        logger.exception("automatic send check failed for person %s", person_id)


def should_consider_sending(sequence_index: int, params: dict[str, Any]) -> bool:
    """Only a first message, and never one someone is shown a Send card for."""
    return sequence_index == 0 and not params.get("hold")


async def draft_outreach_job(ctx: dict[str, Any], run_id: str, user_id: str, goal_id: str) -> None:
    async def work(db: AsyncSession) -> object:
        run = await pipeline_run_db.get_pipeline_run(
            db, user_id=UUID(user_id), run_id=UUID(run_id), goal_id=UUID(goal_id)
        )
        params = (run.params if run else None) or {}
        person_id = UUID(params["person_id"])
        sequence_index = int(params.get("sequence_index", 0))
        angle = str(params.get("angle", ""))
        if (
            agent_handoff.enabled()
            and params.get("writer") != "api"
            and await agent_handoff.hand_off_draft(
                db,
                run_id=UUID(run_id),
                user_id=UUID(user_id),
                goal_id=UUID(goal_id),
                person_id=person_id,
                sequence_index=sequence_index,
                angle=angle,
                hold=bool(params.get("hold")),
            )
        ):
            return HANDED_OFF
        resolved = await llm_resolver.resolve_provider(
            db, user_id=UUID(user_id), purpose="outreach_draft"
        )
        try:
            step = await pipeline_step_db.start_step(
                db, pipeline_run_id=UUID(run_id), step_name=outreach_service.DRAFT_STEP_NAME
            )
            drafts = await outreach_service.draft_outreach(
                db,
                user_id=UUID(user_id),
                goal_id=UUID(goal_id),
                person_id=person_id,
                provider=resolved.provider,
                sequence_index=sequence_index,
                angle=angle,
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
            if should_consider_sending(sequence_index, params):
                await _consider_automatic_send(
                    db, user_id=UUID(user_id), goal_id=UUID(goal_id), person_id=person_id
                )
        finally:
            await resolved.aclose()

    await run_pipeline_job("draft_outreach_job", UUID(run_id), work)
