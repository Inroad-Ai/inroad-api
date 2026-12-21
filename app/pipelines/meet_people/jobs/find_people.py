from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import pipeline_run as pipeline_run_db
from app.jobs.pipeline_job import run_pipeline_job
from app.pipelines.meet_people.graph.build import build_meet_people_graph
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.services import people_search, runs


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
        sourcing = people_search.open_client()
        try:
            state = MeetPeopleState(
                db=db,
                sourcing=sourcing,
                pipeline_run_id=run_uuid,
                user_id=user_uuid,
                goal_id=UUID(goal_id),
                intent=start.intent,
                redis=ctx.get("redis"),
                start_round=start.start_round,
                round=start.start_round,
                plan=start.plan,
                find_more=start.find_more,
            )
            # Up to 3 rounds of 5 nodes, then 3 more: well inside 50.
            await build_meet_people_graph().ainvoke(state, {"recursion_limit": 50})
        finally:
            await sourcing.aclose()
        return None

    await run_pipeline_job("find_people_job", run_uuid, work)
