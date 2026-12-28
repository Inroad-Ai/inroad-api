"""arq job: looks for someone to write to about one saved job."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.pipeline_job import run_pipeline_job
from app.services import job_people


async def find_job_people(ctx: dict[str, Any], run_id: str, user_id: str, goal_id: str) -> None:
    async def work(db: AsyncSession) -> object:
        return await job_people.find(
            db, user_id=UUID(user_id), goal_id=UUID(goal_id), run_id=UUID(run_id)
        )

    await run_pipeline_job("find_job_people", UUID(run_id), work)
