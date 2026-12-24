from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_run as pipeline_run_db
from app.db.session import async_session_factory
from app.jobs.pipeline_job import run_pipeline_job
from app.pipelines.meet_people.services import agent_stage, runs, search_run
from app.services import agent_handoff


async def find_people_job(ctx: dict[str, Any], run_id: str, user_id: str, goal_id: str) -> None:
    run_uuid, user_uuid = UUID(run_id), UUID(user_id)

    async def work(db: AsyncSession) -> object:
        start = await runs.load_start(db, user_id=user_uuid, run_id=run_uuid)
        # A run started from the goal alone records the words it searches for.
        await pipeline_run_db.merge_params(
            db,
            user_id=user_uuid,
            run_id=run_uuid,
            values={"intent": start.intent.model_dump(mode="json")},
        )
        if agent_handoff.enabled():
            return await agent_handoff.hand_off(
                db,
                run_id=run_uuid,
                user_id=user_uuid,
                goal_id=UUID(goal_id),
                journey="meet_people",
                kind=runs.KIND,
            )
        await search_run.search(
            db,
            user_id=user_uuid,
            goal_id=UUID(goal_id),
            run_id=run_uuid,
            start=start,
            redis=ctx.get("redis"),
        )
        return None

    await run_pipeline_job("find_people_job", run_uuid, work)


async def meet_people_agent_stage_job(ctx: dict[str, Any], run_id: str, user_id: str) -> None:
    """The search of a run handed to inroad-agents; agents reads its status."""
    async with async_session_factory() as db:
        await agent_stage.run_stage(
            db, ctx.get("redis"), user_id=UUID(user_id), run_id=UUID(run_id)
        )
