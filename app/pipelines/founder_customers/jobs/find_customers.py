from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import async_session_factory
from app.jobs.pipeline_job import HANDED_OFF, run_pipeline_job
from app.pipelines.founder_customers.graph.build import build_founder_customers_graph
from app.pipelines.founder_customers.graph.state import FounderCustomersState
from app.pipelines.founder_customers.services import (
    agent_stages,
    founder_runs,
    founder_search,
    search_stop,
)
from app.services import agent_handoff


async def find_customers_job(ctx: dict[str, Any], run_id: str, user_id: str, goal_id: str) -> None:
    run_uuid, user_uuid = UUID(run_id), UUID(user_id)

    async def work(db: AsyncSession) -> object:
        if agent_handoff.enabled():
            return await agent_handoff.hand_off(
                db,
                run_id=run_uuid,
                user_id=user_uuid,
                goal_id=UUID(goal_id),
                journey="founder",
                kind="founder_customers",
            )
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
        except Exception:
            await db.rollback()
            if not await search_stop.is_stopped(db, run_uuid):
                raise
        finally:
            await sourcing.aclose()
        # A stopped run has already ended: HANDED_OFF leaves its row as it is.
        return HANDED_OFF if await search_stop.is_stopped(db, run_uuid) else None

    await run_pipeline_job("find_customers_job", run_uuid, work)


async def founder_agent_stage_job(
    ctx: dict[str, Any], run_id: str, user_id: str, stage: str
) -> None:
    """One stage of a run handed to inroad-agents; agents reads its status."""
    async with async_session_factory() as db:
        await agent_stages.run_stage(db, user_id=UUID(user_id), run_id=UUID(run_id), stage=stage)
