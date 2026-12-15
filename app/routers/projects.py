"""/api/projects: work the person asks for, run by inroad-agents in the
background (find, research, people, draft) and stopped for their approval.
The user's JWT is checked here; agents gets a capability for that user only.
HTTP only."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import MATCH_PER_USER
from app.schemas.agents import ProjectIn
from app.services import agent_capability, agents_client

router = APIRouter(prefix="/api/projects", tags=["projects"])

# Long enough for research to finish; resuming mints a fresh one.
PROJECT_CAPABILITY_TTL_SECONDS = 3 * 60 * 60
_NOT_FOUND = AppError("project_not_found", "Project not found", status_code=404)
_NOT_READY = AppError("project_not_ready", "There is nothing to approve yet.", status_code=409)


async def _relay(
    method: str,
    path: str,
    *,
    json: dict[str, Any] | None = None,
    params: dict[str, str] | None = None,
) -> Any:
    if not agents_client.available():
        raise agents_client.AGENTS_UNAVAILABLE
    scope = "plans:read" if method == "GET" else "plans:write"
    response = await agents_client.call(method, path, scope=scope, json=json, params=params)
    if response.status_code == 404:
        raise _NOT_FOUND
    if response.status_code == 409:
        raise _NOT_READY
    if response.status_code >= 400:
        raise agents_client.AGENTS_UNAVAILABLE
    return response.json()


async def _with_capability(user_id: UUID, body: dict[str, Any]) -> dict[str, Any]:
    capability = await agent_capability.mint(user_id, ttl_seconds=PROJECT_CAPABILITY_TTL_SECONDS)
    return {**body, "user_id": str(user_id), "capability": capability}


@router.post("/preview", dependencies=[Depends(limit_by_user(MATCH_PER_USER))])
async def preview(body: ProjectIn, user_id: UUID = Depends(require_user_id)) -> Any:
    payload = await _with_capability(user_id, body.model_dump(mode="json"))
    return await _relay("POST", "/v1/projects/preview", json=payload)


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(limit_by_user(MATCH_PER_USER))],
)
async def create(body: ProjectIn, user_id: UUID = Depends(require_user_id)) -> Any:
    payload = await _with_capability(user_id, body.model_dump(mode="json"))
    return await _relay("POST", "/v1/projects", json=payload)


@router.get("")
async def list_projects(user_id: UUID = Depends(require_user_id)) -> Any:
    return await _relay("GET", "/v1/projects", params={"user_id": str(user_id)})


@router.get("/{project_id}")
async def open_project(project_id: UUID, user_id: UUID = Depends(require_user_id)) -> Any:
    return await _relay("GET", f"/v1/projects/{project_id}", params={"user_id": str(user_id)})


@router.post("/{project_id}/pause")
async def pause(project_id: UUID, user_id: UUID = Depends(require_user_id)) -> Any:
    return await _relay("POST", f"/v1/projects/{project_id}/pause", json={"user_id": str(user_id)})


@router.post("/{project_id}/resume")
async def resume(project_id: UUID, user_id: UUID = Depends(require_user_id)) -> Any:
    payload = await _with_capability(user_id, {})
    return await _relay("POST", f"/v1/projects/{project_id}/resume", json=payload)


@router.post("/{project_id}/approve")
async def approve(project_id: UUID, user_id: UUID = Depends(require_user_id)) -> Any:
    """The person reviewed the drafts. Marks the project done; sends nothing."""
    return await _relay(
        "POST", f"/v1/projects/{project_id}/approve", json={"user_id": str(user_id)}
    )
