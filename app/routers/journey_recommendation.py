"""/api/journey-recommendation: which path fits a person, recommended by
inroad-agents' Journey Recommender from their two onboarding answers and what
onboarding found about them. The user's JWT is checked here; only their id,
their answers and short facts (never links or contact details) cross. HTTP only."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import ASK_PER_USER
from app.db.session import get_db
from app.routers.tailor import _relay
from app.services import agent_capability, agent_journey

router = APIRouter(prefix="/api/journey-recommendation", tags=["journey-recommendation"])

_NOTHING_TO_READ = AppError(
    "nothing_to_read", "Say who you are or what you want first.", status_code=422
)


class RecommendIn(BaseModel):
    """What they want and who they are, in their words; either is enough."""

    goal: str = Field(default="", max_length=600)
    about: str = Field(default="", max_length=600)


@router.post("", dependencies=[Depends(limit_by_user(ASK_PER_USER))])
async def recommend(
    body: RecommendIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Any:
    if not (body.goal.strip() or body.about.strip()):
        raise _NOTHING_TO_READ
    capability = await agent_capability.mint(user_id)
    # Role, company, skills: read here from what onboarding saved, never sent by the browser.
    facts = await agent_journey.facts_for(db, user_id=user_id)
    return await _relay(
        "POST",
        "/v1/journey-recommendation",
        scope="plans:read",
        json={
            "user_id": str(user_id),
            "goal": body.goal,
            "about": body.about,
            "facts": facts,
            "capability": capability,
        },
    )
