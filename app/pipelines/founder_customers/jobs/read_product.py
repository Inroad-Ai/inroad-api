from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_run as pipeline_run_db
from app.jobs.pipeline_job import run_pipeline_job
from app.pipelines.founder_customers.core.errors import FounderRunNotFound
from app.pipelines.founder_customers.services import first_search, founder_search, product_reads


async def read_product_job(ctx: dict[str, Any], run_id: str, user_id: str, goal_id: str) -> None:
    """Asks sourcing to read the founder's website and keeps the suggested
    rows, then starts the first search when the founder asked for it."""
    run_uuid, user_uuid = UUID(run_id), UUID(user_id)

    async def work(db: AsyncSession) -> object:
        run = await pipeline_run_db.get_pipeline_run(db, user_id=user_uuid, run_id=run_uuid)
        if run is None or run.kind != product_reads.KIND:
            raise FounderRunNotFound()
        sourcing = founder_search.open_client()
        try:
            result = await product_reads.read_site(
                sourcing, run_id=run_uuid, website=product_reads.website_of(run)
            )
        finally:
            await sourcing.aclose()
        await product_reads.save_result(db, user_id=user_uuid, run_id=run_uuid, result=result)
        await first_search.start_after_read(db, user_id=user_uuid, run=run, result=result)
        return None

    await run_pipeline_job("read_product_job", run_uuid, work)
