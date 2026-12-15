from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.pipeline_job import run_pipeline_job
from app.pipelines.founder_customers.graph.build import build_founder_customers_graph
from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.services import founder_runs, founder_search


async def find_customers_job(ctx: dict[str, Any], run_id: str, user_id: str, goal_id: str) -> None:
    run_uuid, user_uuid = UUID(run_id), UUID(user_id)

    async def work(db: AsyncSession) -> None:
        profile = await founder_runs.load_profile(db, user_id=user_uuid, run_id=run_uuid)
        sourcing = founder_search.open_client()
        try:
            state = FounderCustomersState(
                db=db,
                sourcing=sourcing,
                pipeline_run_id=run_uuid,
                user_id=user_uuid,
                profile=profile,
            )
            await build_founder_customers_graph().ainvoke(state)
        finally:
            await sourcing.aclose()

    await run_pipeline_job("find_customers_job", run_uuid, work)
