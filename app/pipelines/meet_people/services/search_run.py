"""One meet people search on a run: the graph, with the run's words and round.
Used by the queued job and by the stage inroad-agents starts."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.meet_people.graph.build import build_meet_people_graph
from app.pipelines.meet_people.graph.state import MeetPeopleState
from app.pipelines.meet_people.services import people_search
from app.pipelines.meet_people.services.runs import RunStart


async def search(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID, start: RunStart, redis: Any
) -> None:
    sourcing = people_search.open_client()
    try:
        state = MeetPeopleState(
            db=db,
            sourcing=sourcing,
            pipeline_run_id=run_id,
            user_id=user_id,
            goal_id=goal_id,
            intent=start.intent,
            redis=redis,
            start_round=start.start_round,
            round=start.start_round,
            plan=start.plan,
            find_more=start.find_more,
        )
        # Up to 3 rounds of 5 nodes, then 3 more: well inside 50.
        await build_meet_people_graph().ainvoke(state, {"recursion_limit": 50})
    finally:
        await sourcing.aclose()
