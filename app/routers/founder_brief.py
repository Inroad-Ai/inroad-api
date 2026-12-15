"""/api founder brief: the Market, Partnerships, Go to market and People
views for a founder goal, written by inroad-agents' Market Mapper in the
background. The user's JWT is checked here; agents gets a capability for
that user only. HTTP only."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import MATCH_PER_USER
from app.journeys.job_seeker.scope import selected_goal_id
from app.routers.tailor import _relay
from app.services import agent_capability

router = APIRouter(prefix="/api/founder-brief", tags=["founder-brief"])

_NO_BRIEF = AppError("founder_brief_not_found", "No market brief yet.", status_code=404)


@router.post("", dependencies=[Depends(limit_by_user(MATCH_PER_USER))])
async def start_brief(
    goal_id: UUID = Depends(selected_goal_id), user_id: UUID = Depends(require_user_id)
) -> Any:
    capability = await agent_capability.mint(user_id)
    return await _relay(
        "POST",
        "/v1/founder-brief",
        json={"user_id": str(user_id), "goal_id": str(goal_id), "capability": capability},
    )


@router.get("/latest")
async def latest_brief(
    goal_id: UUID = Depends(selected_goal_id), user_id: UUID = Depends(require_user_id)
) -> Any:
    return await _relay(
        "GET",
        "/v1/founder-brief/latest",
        not_found=_NO_BRIEF,
        params={"user_id": str(user_id), "goal_id": str(goal_id)},
    )


@router.get("/{job_id}")
async def read_brief(
    job_id: str = Path(..., pattern=r"^[0-9a-f]{32}$"),
    user_id: UUID = Depends(require_user_id),
) -> Any:
    return await _relay(
        "GET", f"/v1/founder-brief/{job_id}", not_found=_NO_BRIEF, params={"user_id": str(user_id)}
    )
