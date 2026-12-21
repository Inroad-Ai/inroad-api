"""/api tailoring: suggestions to fit the resume to one role, written by
inroad-agents in the background. The user's JWT is checked here; agents gets
a capability for that user only. HTTP only."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import OUTREACH_DRAFT_PER_USER
from app.journeys.job_seeker.scope import selected_goal_id
from app.services import agent_capability, agents_client

router = APIRouter(prefix="/api", tags=["tailor"])

_NOT_FOUND = AppError("tailor_not_found", "No such tailoring.", status_code=404)


class TailorIn(BaseModel):
    role: str | None = Field(default=None, max_length=300)


async def _relay(
    method: str,
    path: str,
    *,
    not_found: AppError = _NOT_FOUND,
    scope: str | None = None,
    **kwargs: Any,
) -> Any:
    if not agents_client.available():
        raise agents_client.AGENTS_UNAVAILABLE
    scope = scope or ("plans:read" if method == "GET" else "plans:write")
    response = await agents_client.call(method, path, scope=scope, **kwargs)
    if response.status_code == 404:
        raise not_found
    if response.status_code >= 400:
        raise agents_client.AGENTS_UNAVAILABLE
    return response.json()


@router.post(
    "/companies/{company_id}/tailor",
    dependencies=[Depends(limit_by_user(OUTREACH_DRAFT_PER_USER))],
)
async def start_tailoring(
    company_id: UUID,
    body: TailorIn,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
) -> Any:
    capability = await agent_capability.mint(user_id)
    return await _relay(
        "POST",
        "/v1/tailor",
        json={
            "user_id": str(user_id),
            "goal_id": str(goal_id),
            "company_id": str(company_id),
            "role": body.role,
            "capability": capability,
        },
    )


@router.get("/tailor/{job_id}")
async def get_tailoring(
    job_id: str = Path(..., pattern=r"^[0-9a-f]{32}$"),
    user_id: UUID = Depends(require_user_id),
) -> Any:
    return await _relay("GET", f"/v1/tailor/{job_id}", params={"user_id": str(user_id)})
