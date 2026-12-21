from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.goals import runs as goal_runs
from app.goals import service as goals_service
from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.models.goal import Goal
from app.pipelines.meet_people.schemas.meet import MeetGoalPeople, MeetPeopleRun
from app.pipelines.meet_people.services import runs

JOURNEY = "meet_people"


async def _meet_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Goal:
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.journey != JOURNEY:
        raise AppError("goal_not_found", "Goal not found", status_code=404)
    return goal


async def start_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, find_more: bool = False
) -> MeetPeopleRun:
    """Searches for the people the goal describes; the run in flight if one is.
    Find more goes on past the rounds the last search used."""
    goal = await _meet_goal(db, user_id=user_id, goal_id=goal_id)
    intent = MeetPeopleIntent.model_validate(goal.intent)
    run = await runs.start_run(
        db, user_id=user_id, goal_id=goal.id, intent=intent, find_more=find_more
    )
    return await runs.read_run(db, user_id=user_id, run=run)


async def get_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID) -> MeetPeopleRun:
    await _meet_goal(db, user_id=user_id, goal_id=goal_id)
    run = await goal_runs.get_goal_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    return await runs.read_run(db, user_id=user_id, run=run)


async def stop_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID, keep: bool
) -> MeetPeopleRun:
    await _meet_goal(db, user_id=user_id, goal_id=goal_id)
    run = await goal_runs.get_goal_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    await runs.stop_run(db, user_id=user_id, run=run, keep=keep)
    return await runs.read_run(db, user_id=user_id, run=run)


async def get_latest_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> MeetPeopleRun:
    await _meet_goal(db, user_id=user_id, goal_id=goal_id)
    run = await goal_runs.get_latest_goal_run(db, user_id=user_id, goal_id=goal_id, kind=runs.KIND)
    return await runs.read_run(db, user_id=user_id, run=run)


async def get_goal_people(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> MeetGoalPeople:
    await _meet_goal(db, user_id=user_id, goal_id=goal_id)
    return await runs.goal_people(db, user_id=user_id, goal_id=goal_id)
