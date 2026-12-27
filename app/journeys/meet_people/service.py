from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.goals import runs as goal_runs
from app.goals import service as goals_service
from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.models.goal import Goal
from app.models.person import Person
from app.pipelines.meet_people.schemas.meet import MeetGoalPeople, MeetPeopleRun
from app.pipelines.meet_people.services import runs
from app.services import people_records

JOURNEY = "meet_people"
# Journeys whose people come from this journey's search: a general goal borrows it.
FINDS_PEOPLE = frozenset({JOURNEY, "general"})


_NOT_FOUND = AppError("goal_not_found", "Goal not found", status_code=404)


async def meet_goal(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> Goal:
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.journey != JOURNEY:
        raise _NOT_FOUND
    return goal


async def meet_person(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID
) -> tuple[Goal, Person]:
    """A goal of another journey is goal_not_found; a person of another user or
    goal is person_not_found."""
    goal = await meet_goal(db, user_id=user_id, goal_id=goal_id)
    person = await people_records.get_person(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    return goal, person


async def start_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, find_more: bool = False
) -> MeetPeopleRun:
    """Searches for the people the goal describes; the run in flight if one is.
    Find more goes on past the rounds the last search used."""
    goal = await meet_goal(db, user_id=user_id, goal_id=goal_id)
    intent = MeetPeopleIntent.model_validate(goal.intent)
    run = await runs.start_run(
        db, user_id=user_id, goal_id=goal.id, intent=intent, find_more=find_more
    )
    return await runs.read_run(db, user_id=user_id, run=run)


async def get_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID) -> MeetPeopleRun:
    await meet_goal(db, user_id=user_id, goal_id=goal_id)
    run = await goal_runs.get_goal_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    return await runs.read_run(db, user_id=user_id, run=run)


async def stop_run(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, run_id: UUID, keep: bool
) -> MeetPeopleRun:
    await meet_goal(db, user_id=user_id, goal_id=goal_id)
    run = await goal_runs.get_goal_run(db, user_id=user_id, goal_id=goal_id, run_id=run_id)
    await runs.stop_run(db, user_id=user_id, run=run, keep=keep)
    return await runs.read_run(db, user_id=user_id, run=run)


async def get_latest_run(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> MeetPeopleRun:
    await meet_goal(db, user_id=user_id, goal_id=goal_id)
    run = await goal_runs.get_latest_goal_run(db, user_id=user_id, goal_id=goal_id, kind=runs.KIND)
    return await runs.read_run(db, user_id=user_id, run=run)


async def get_goal_people(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> MeetGoalPeople:
    goal = await goals_service.get_goal(db, user_id=user_id, goal_id=goal_id)
    if goal.journey not in FINDS_PEOPLE:
        raise _NOT_FOUND
    return await runs.goal_people(db, user_id=user_id, goal_id=goal_id)
