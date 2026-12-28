from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.pipeline_job import run_pipeline_job
from app.services import profile_found
from app.services.onboarding import lookup


async def profile_lookup_job(ctx: dict[str, Any], run_id: str, user_id: str) -> None:
    client = lookup.build_client()

    async def work(db: AsyncSession) -> None:
        await profile_found.run(db, user_id=UUID(user_id), run_id=UUID(run_id), client=client)

    try:
        await run_pipeline_job("profile_lookup_job", UUID(run_id), work)
    finally:
        if client is not None:
            await client.aclose()
