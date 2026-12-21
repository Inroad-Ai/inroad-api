from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.goals import db as goals_db
from app.goals import service as goals_service
from app.goals.schemas import GoalCreate, GoalUpdate
from app.journeys.job_seeker.schemas import JobSeekerIntent
from app.models.goal import Goal
from app.services import profile as profile_service

JOURNEY = "job_seeker"
DEFAULT_TITLE = "Job search"


async def find_default_goal(db: AsyncSession, *, user_id: UUID) -> Goal | None:
    """The person's own job search: the oldest live job_seeker goal, active
    ones first. What the pre-goals endpoints act on."""
    goals = [
        goal
        for goal in await goals_db.list_goals(db, user_id=user_id)
        if goal.journey == JOURNEY and goal.status != "done"
    ]
    goals.sort(key=lambda goal: goal.status != "active")
    return goals[0] if goals else None


async def default_goal(db: AsyncSession, *, user_id: UUID) -> Goal:
    """Creates the person's job search from their profile when they have none,
    and keeps an existing one in step with the profile they just edited."""
    goal = await find_default_goal(db, user_id=user_id)
    if goal is None:
        try:
            return await goals_service.create_goal(
                db, user_id=user_id, body=GoalCreate(journey=JOURNEY, title=DEFAULT_TITLE)
            )
        except AppError as exc:
            # A parallel request made it first; that one is the default.
            if exc.code != "goal_duplicate":
                raise
            goal = await find_default_goal(db, user_id=user_id)
            if goal is None:
                raise
    facts = await profile_service.find_snapshot(db, user_id=user_id)
    if facts is None:
        return goal
    current = JobSeekerIntent.model_validate(goal.intent)
    fresh = JobSeekerIntent.model_validate(facts.model_dump())
    if current == fresh:
        return goal
    return await goals_service.update_goal(
        db, user_id=user_id, goal_id=goal.id, body=GoalUpdate(intent=fresh.model_dump(mode="json"))
    )


async def refresh_if_default(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> None:
    """Brings the default job search's intent up to date with the profile
    before a match reads it. The web always names the selected goal, so the
    sync in default_goal would otherwise never run after onboarding. Other
    job searches keep the intent they were given."""
    goal = await find_default_goal(db, user_id=user_id)
    if goal is not None and goal.id == goal_id:
        await default_goal(db, user_id=user_id)


async def current_default_goal(db: AsyncSession, *, user_id: UUID) -> Goal | None:
    """Like default_goal, but a read: never creates a goal."""
    if await find_default_goal(db, user_id=user_id) is None:
        return None
    return await default_goal(db, user_id=user_id)
