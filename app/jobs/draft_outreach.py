"""arq job for outreach drafting. Thin: the shared lifecycle in
pipeline_job.py claims and finishes the run, services/outreach.py drafts.
The provider is resolved here, per user, so a user's own key is used on the
worker exactly as it would be in a request."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_step as pipeline_step_db
from app.jobs.pipeline_job import run_pipeline_job
from app.services import llm_resolver
from app.services import outreach as outreach_service


async def draft_outreach_job(
    ctx: dict[str, Any], run_id: str, user_id: str, person_id: str, sequence_index: int
) -> None:
    async def work(db: AsyncSession) -> None:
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
                person_id=UUID(person_id),
                provider=resolved.provider,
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
        finally:
            await resolved.aclose()

    await run_pipeline_job("draft_outreach_job", UUID(run_id), work)
