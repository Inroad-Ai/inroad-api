"""/api/ask: Ask Inroad. The user's JWT is checked here; the conversation runs
in inroad-agents and its live events (answer text, tool calls, approvals) are
relayed as SSE. HTTP only."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path
from fastapi.responses import StreamingResponse

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import ASK_PER_USER
from app.schemas.agents import AskMessageIn, AskResumeIn
from app.services import agent_capability, agents_client

router = APIRouter(prefix="/api/ask", tags=["ask"])

_THREAD = r"^[A-Za-z0-9_-]{8,64}$"
_SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}


def _sse(stream: Any) -> StreamingResponse:
    return StreamingResponse(stream, media_type="text/event-stream", headers=_SSE_HEADERS)


@router.get("/threads")
async def list_threads(user_id: UUID = Depends(require_user_id)) -> Any:
    if not agents_client.available():
        raise agents_client.AGENTS_UNAVAILABLE
    response = await agents_client.call(
        "GET", "/v1/conversations", scope="conversations:write", params={"user_id": str(user_id)}
    )
    if response.status_code != 200:
        raise agents_client.AGENTS_UNAVAILABLE
    return response.json()


@router.post(
    "/threads/{thread_id}/messages",
    dependencies=[Depends(limit_by_user(ASK_PER_USER))],
)
async def send_message(
    body: AskMessageIn,
    thread_id: str = Path(..., pattern=_THREAD),
    user_id: UUID = Depends(require_user_id),
) -> StreamingResponse:
    if not agents_client.available():
        raise agents_client.AGENTS_UNAVAILABLE
    capability = await agent_capability.mint(user_id)
    return _sse(
        await agents_client.stream(
            "POST",
            f"/v1/conversations/{thread_id}/messages",
            scope="conversations:write",
            json={
                "user_id": str(user_id),
                "text": body.text,
                "goal_id": str(body.goal_id) if body.goal_id else None,
                "capability": capability,
            },
        )
    )


@router.get("/threads/{thread_id}/turns/{turn_id}/events")
async def replay_turn(
    thread_id: str = Path(..., pattern=_THREAD),
    turn_id: str = Path(..., pattern=_THREAD),
    user_id: UUID = Depends(require_user_id),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    if not agents_client.available():
        raise agents_client.AGENTS_UNAVAILABLE
    return _sse(
        await agents_client.stream(
            "GET",
            f"/v1/conversations/{thread_id}/turns/{turn_id}/events",
            scope="conversations:write",
            params={"user_id": str(user_id)},
            last_event_id=last_event_id,
        )
    )


@router.post(
    "/threads/{thread_id}/resume",
    dependencies=[Depends(limit_by_user(ASK_PER_USER))],
)
async def resume(
    body: AskResumeIn,
    thread_id: str = Path(..., pattern=_THREAD),
    user_id: UUID = Depends(require_user_id),
) -> StreamingResponse:
    if not agents_client.available():
        raise agents_client.AGENTS_UNAVAILABLE
    capability = await agent_capability.mint(user_id)
    return _sse(
        await agents_client.stream(
            "POST",
            f"/v1/conversations/{thread_id}/resume",
            scope="conversations:write",
            json={"user_id": str(user_id), **body.model_dump(), "capability": capability},
        )
    )


@router.get("/plans/{plan_id}/events")
async def plan_events(
    plan_id: UUID,
    user_id: UUID = Depends(require_user_id),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    if not agents_client.available():
        raise agents_client.AGENTS_UNAVAILABLE
    return _sse(
        await agents_client.stream(
            "GET",
            f"/v1/plans/{plan_id}/events",
            scope="plans:read",
            params={"user_id": str(user_id)},
            last_event_id=last_event_id,
        )
    )
