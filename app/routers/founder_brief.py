"""/api founder brief: the Market, Partnerships, Go to market and People
views for a founder goal, written by inroad-agents' Market Mapper in the
background. The user's JWT is checked here; agents gets a capability for
that user only. HTTP only."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import UNPAID_WORK_PER_USER
from app.db.session import get_db
from app.journeys.job_seeker.scope import selected_goal_id
from app.routers.tailor import _relay
from app.services import agent_capability, agent_founder_brief

router = APIRouter(prefix="/api/founder-brief", tags=["founder-brief"])

_NO_BRIEF = AppError("founder_brief_not_found", "No market brief yet.", status_code=404)


@router.post("", dependencies=[Depends(limit_by_user(UNPAID_WORK_PER_USER))])
async def start_brief(
    product_id: UUID | None = Query(default=None),
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> Any:
    """With a product id, the brief is about that product."""
    if product_id is not None:
        await agent_founder_brief.choose_product(
            db, user_id=user_id, goal_id=goal_id, product_id=product_id
        )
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
