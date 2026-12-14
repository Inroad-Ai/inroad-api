from pydantic import BaseModel, ConfigDict

from app.journeys.spec import JourneySpec


class FakeIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_roles: list[str] = []
    note: str = ""


def fake_journey(key: str = "fake", kinds: tuple[str, ...] = ("fake_run",)) -> JourneySpec:
    return JourneySpec(
        key=key,
        label=key,
        intent_model=FakeIntent,
        profile_fields=("target_roles",),
        run_kinds=kinds,
        pipelines={kind: f"{kind}_job" for kind in kinds},
    )


async def goal_for(db, user_id, journey: str = "job_seeker"):
    """The user's one goal of this journey, created empty on first use."""
    from app.goals import db as goals_db

    for goal in await goals_db.list_goals(db, user_id=user_id):
        if goal.journey == journey:
            return goal
    return await goals_db.create_goal(
        db, user_id=user_id, journey=journey, title=f"{journey} goal", intent={}
    )


async def goal_id_for(db, user_id, journey: str = "job_seeker"):
    return (await goal_for(db, user_id, journey)).id
