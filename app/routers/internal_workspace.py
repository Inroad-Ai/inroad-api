"""/internal/v1: what Ask reads and changes in a goal's workspace. Same callers and
capability as internal_agents.py. HTTP only; see services/agent_workspace.py and
services/agent_actions.py."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.analytics import mark_agent_request
from app.db.session import get_db
from app.routers.internal_agents import READ, WRITE
from app.schemas.agent_workspace import ActionOut, WorkspaceAction, WorkspaceOut
from app.services import agent_actions, agent_workspace

router = APIRouter(
    prefix="/internal/v1/users/{user_id}/goals/{goal_id}",
    tags=["internal-agents"],
    include_in_schema=False,
    dependencies=[Depends(mark_agent_request)],
)


@router.get("/workspace", response_model=WorkspaceOut, dependencies=READ)
async def workspace(
    user_id: UUID,
    goal_id: UUID,
    search: str | None = Query(default=None, max_length=100),
    db: AsyncSession = Depends(get_db),
) -> WorkspaceOut:
    return await agent_workspace.read(db, user_id=user_id, goal_id=goal_id, search=search)


@router.post("/actions", response_model=ActionOut, dependencies=WRITE)
async def act(
    user_id: UUID, goal_id: UUID, action: WorkspaceAction, db: AsyncSession = Depends(get_db)
) -> ActionOut:
    changed = await agent_actions.carry_out(db, user_id=user_id, goal_id=goal_id, action=action)
    return ActionOut(changed=changed)
