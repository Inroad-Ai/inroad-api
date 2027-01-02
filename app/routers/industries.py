"""/api/industries: explore an industry from the data Introlee holds, mapped by
inroad-agents' Industry Mapper in the background. Public data only; the
user's JWT is checked here and only their id crosses. HTTP only."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import UNPAID_WORK_PER_USER
from app.routers.tailor import _relay
from app.services import agent_capability

router = APIRouter(prefix="/api/industries", tags=["industries"])

_NOT_FOUND = AppError("exploration_not_found", "No such exploration.", status_code=404)


class ExploreIn(BaseModel):
    industry: str = Field(min_length=2, max_length=80)


@router.post("", dependencies=[Depends(limit_by_user(UNPAID_WORK_PER_USER))])
async def explore(body: ExploreIn, user_id: UUID = Depends(require_user_id)) -> Any:
    capability = await agent_capability.mint(user_id)
    return await _relay(
        "POST",
        "/v1/industries",
        json={"user_id": str(user_id), "industry": body.industry, "capability": capability},
    )


@router.get("/{job_id}")
async def read_exploration(
    job_id: str = Path(..., pattern=r"^[0-9a-f]{32}$"),
    user_id: UUID = Depends(require_user_id),
) -> Any:
    return await _relay(
        "GET", f"/v1/industries/{job_id}", not_found=_NOT_FOUND, params={"user_id": str(user_id)}
    )
