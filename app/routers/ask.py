"""/api/ask: Ask Introlee. The user's JWT is checked here; the conversation runs
in inroad-agents and its live events (answer text, tool calls, approvals) are
relayed as SSE. HTTP only."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Header, Path, Response, UploadFile, status
from fastapi.responses import StreamingResponse

from app.billing import credits
from app.core.arq_pool import get_arq_pool
from app.core.auth import require_user_id
from app.core.errors import AppError
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import ASK_FILE_PER_USER, ASK_PER_USER
from app.db.session import async_session_factory
from app.schemas.agents import AskFileOut, AskMessageIn, AskResumeIn
from app.services import agent_capability, agent_workspace, agents_client, ask_files

router = APIRouter(prefix="/api/ask", tags=["ask"])

_THREAD = r"^[A-Za-z0-9_-]{8,64}$"
_SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}


def _sse(stream: Any) -> StreamingResponse:
    return StreamingResponse(stream, media_type="text/event-stream", headers=_SSE_HEADERS)


def get_redis() -> Any:
    return get_arq_pool()


@router.post(
    "/files",
    status_code=status.HTTP_201_CREATED,
    response_model=AskFileOut,
    dependencies=[Depends(limit_by_user(ASK_FILE_PER_USER))],
)
async def attach_file(
    file: UploadFile = File(...),
    user_id: UUID = Depends(require_user_id),
    redis: Any = Depends(get_redis),
) -> AskFileOut:
    if not agents_client.available():
        raise agents_client.AGENTS_UNAVAILABLE
    async with credits.paid(user_id, "ask_file"):
        data = await file.read(ask_files.MAX_BYTES + 1)
        return await ask_files.read(redis, user_id=user_id, data=data, filename=file.filename)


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


_THREAD_NOT_FOUND = AppError("thread_not_found", "Conversation not found", status_code=404)


@router.get("/threads/{thread_id}/messages")
async def open_thread(
    thread_id: str = Path(..., pattern=_THREAD), user_id: UUID = Depends(require_user_id)
) -> Any:
    return await _thread_call("GET", f"/v1/conversations/{thread_id}/messages", user_id)


@router.delete("/threads/{thread_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_thread(
    thread_id: str = Path(..., pattern=_THREAD), user_id: UUID = Depends(require_user_id)
) -> Response:
    await _thread_call("DELETE", f"/v1/conversations/{thread_id}", user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _thread_call(method: str, path: str, user_id: UUID) -> Any:
    if not agents_client.available():
        raise agents_client.AGENTS_UNAVAILABLE
    response = await agents_client.call(
        method, path, scope="conversations:write", params={"user_id": str(user_id)}
    )
    if response.status_code == 404:
        raise _THREAD_NOT_FOUND
    if response.status_code >= 400:
        raise agents_client.AGENTS_UNAVAILABLE
    return response.json() if response.content else None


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
    files = (
        await ask_files.attached(get_redis(), user_id=user_id, file_ids=body.file_ids)
        if body.file_ids
        else []
    )
    viewing = None
    if body.goal_id and body.viewing_id:
        # A session of its own: get_db would hold one for as long as the answer streams.
        async with async_session_factory() as db:
            viewing = await agent_workspace.viewing(
                db, user_id=user_id, goal_id=body.goal_id, record_id=body.viewing_id
            )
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
                "viewing": viewing,
                "files": files,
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
    # Approving can start a project or a search that outlives the turn.
    capability = await agent_capability.mint(
        user_id, ttl_seconds=agent_capability.LONG_WORK_TTL_SECONDS
    )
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
