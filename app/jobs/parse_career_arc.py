from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.career_arc_errors import CareerArcInputExpired
from app.core.llm.provider import get_resume_parse_llm_provider
from app.jobs.pipeline_job import run_pipeline_job
from app.services import career_arc_runs
from app.services.career_arc_parse import parse_career_arc_text


async def parse_career_arc_job(ctx: dict[str, Any], run_id: str, user_id: str) -> None:
    redis = ctx["redis"]
    run_uuid, user_uuid = UUID(run_id), UUID(user_id)

    async def report(stage: str, done: int, total: int) -> None:
        await career_arc_runs.set_progress(redis, run_uuid, stage, done, total)

    async def work(db: AsyncSession) -> None:
        text = await career_arc_runs.read_text(redis, user_uuid)
        if text is None:
            raise CareerArcInputExpired()
        result = await parse_career_arc_text(
            text, provider=get_resume_parse_llm_provider(), on_progress=report
        )
        await career_arc_runs.store_result(redis, run_uuid, result)

    try:
        await run_pipeline_job("parse_career_arc_job", run_uuid, work)
    finally:
        await career_arc_runs.clear_text(redis, user_uuid)
