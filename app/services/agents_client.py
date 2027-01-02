"""The only way this API calls inroad-agents. Signed with the same A-03 key
as sourcing and intelligence calls, audience `inroad-agents`. Unconfigured or
disabled means agents is unavailable, never a fallback to something else."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import httpx

from app.core.errors import AppError
from app.core.service_tokens import ServiceTokenSigner, ServiceTokensNotConfigured
from app.core.settings import settings

AUDIENCE = "inroad-agents"

AGENTS_UNAVAILABLE = AppError(
    "agents_unavailable", "Ask Introlee is not available right now.", status_code=503
)


def reachable() -> bool:
    """An address is set. Onboarding intake needs only this, so its own flag can be on
    while goal runs and Ask Introlee stay off."""
    return bool(settings.agents_base_url)


def available() -> bool:
    return settings.agents_enabled and reachable()


async def _headers(scope: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    try:
        token = await ServiceTokenSigner.from_settings()(audience=AUDIENCE, scope=scope)
    except ServiceTokensNotConfigured as exc:
        raise AGENTS_UNAVAILABLE from exc
    return {"Authorization": f"Bearer {token}", **(extra or {})}


def _client(timeout: float | None = None, *, intake: bool = False) -> httpx.AsyncClient:
    if not (reachable() if intake else available()):
        raise AGENTS_UNAVAILABLE
    return httpx.AsyncClient(
        base_url=settings.agents_base_url,
        timeout=timeout or settings.agents_timeout_seconds,
        follow_redirects=False,
    )


async def call(
    method: str,
    path: str,
    *,
    scope: str,
    json: Any = None,
    params: dict[str, Any] | None = None,
    intake: bool = False,
    timeout: float | None = None,
) -> httpx.Response:
    async with _client(timeout, intake=intake) as client:
        try:
            return await client.request(
                method, path, json=json, params=params, headers=await _headers(scope)
            )
        except httpx.HTTPError as exc:
            raise AGENTS_UNAVAILABLE from exc


async def stream(
    method: str,
    path: str,
    *,
    scope: str,
    json: Any = None,
    params: dict[str, Any] | None = None,
    last_event_id: str | None = None,
) -> AsyncIterator[bytes]:
    """Signs before the response starts, so a misconfiguration is a 503 rather
    than a 200 that breaks mid-stream, then returns the relay. A dropped
    upstream ends the stream; the browser reconnects with Last-Event-ID."""
    if not available():
        raise AGENTS_UNAVAILABLE
    extra = {"Last-Event-ID": last_event_id} if last_event_id else None
    headers = await _headers(scope, extra)
    return _relay(method, path, headers=headers, json=json, params=params)


async def _relay(
    method: str,
    path: str,
    *,
    headers: dict[str, str],
    json: Any,
    params: dict[str, Any] | None,
) -> AsyncIterator[bytes]:
    # No read timeout: keep-alives arrive every 15 s while a turn runs.
    async with _client(timeout=None) as client:
        client.timeout = httpx.Timeout(settings.agents_timeout_seconds, read=None)
        try:
            async with client.stream(
                method, path, json=json, params=params, headers=headers
            ) as response:
                if response.status_code >= 400:
                    code = b"not_found" if response.status_code == 404 else b"agents_unavailable"
                    yield b'data: {"type": "error", "code": "' + code + b'"}\n\n'
                    return
                async for chunk in response.aiter_bytes():
                    yield chunk
        except httpx.HTTPError:
            yield b'data: {"type": "error", "code": "agents_unavailable"}\n\n'


async def start_plan(
    *, user_id: UUID, goal_id: UUID, run_id: UUID, journey: str, kind: str, capability: str
) -> None:
    response = await call(
        "POST",
        "/v1/plans",
        scope="plans:write",
        json={
            "user_id": str(user_id),
            "goal_id": str(goal_id),
            "run_id": str(run_id),
            "journey": journey,
            "kind": kind,
            "trigger": "run_started",
            "capability": capability,
        },
    )
    if response.status_code >= 400:
        raise AGENTS_UNAVAILABLE


async def start_goal_plan(
    *,
    user_id: UUID,
    goal_id: UUID,
    journey: str,
    trigger: str,
    capability: str,
    request: str | None = None,
) -> None:
    """A plan for a goal that has no pipeline run of its own (explore and general)."""
    response = await call(
        "POST",
        "/v1/plans",
        scope="plans:write",
        json={
            "user_id": str(user_id),
            "goal_id": str(goal_id),
            "journey": journey,
            "kind": "research",
            "trigger": trigger,
            "capability": capability,
            "request": request,
        },
    )
    if response.status_code >= 400:
        raise AGENTS_UNAVAILABLE


async def goal_plan(*, user_id: UUID, goal_id: UUID) -> dict[str, Any]:
    """{status, steps} of the goal's newest plan."""
    response = await call(
        "GET", f"/v1/goals/{goal_id}/plan", scope="plans:read", params={"user_id": str(user_id)}
    )
    if response.status_code >= 400:
        raise AGENTS_UNAVAILABLE
    return dict(response.json())


async def goal_suggestions(*, user_id: UUID, goal_id: UUID) -> list[dict[str, Any]]:
    response = await call(
        "GET",
        f"/v1/goals/{goal_id}/suggestions",
        scope="plans:read",
        params={"user_id": str(user_id)},
    )
    if response.status_code >= 400:
        raise AGENTS_UNAVAILABLE
    return list(response.json().get("suggestions", []))


async def start_review(*, user_id: UUID, capability: str, delay_seconds: int = 0) -> None:
    response = await call(
        "POST",
        "/v1/reviews",
        scope="plans:write",
        json={"user_id": str(user_id), "capability": capability, "delay_seconds": delay_seconds},
    )
    if response.status_code >= 400:
        raise AGENTS_UNAVAILABLE


async def plan_steps(*, user_id: UUID, run_id: UUID) -> list[dict[str, Any]]:
    """What the plan for a handed-off run has done so far."""
    response = await call(
        "GET",
        f"/v1/plans/by-run/{run_id}/steps",
        scope="plans:read",
        params={"user_id": str(user_id)},
    )
    if response.status_code >= 400:
        raise AGENTS_UNAVAILABLE
    return list(response.json().get("steps", []))


async def delete_user(user_id: UUID) -> None:
    """Raises unless inroad-agents confirms it erased everything."""
    response = await call("DELETE", f"/v1/users/{user_id}", scope="users:delete")
    if response.status_code >= 400:
        raise AGENTS_UNAVAILABLE


async def start_outreach(
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int,
    run_id: UUID,
    angle: str,
    hold: bool,
    capability: str,
) -> None:
    """Hands one draft run to inroad-agents' Outreach Writer."""
    response = await call(
        "POST",
        "/v1/outreach",
        scope="plans:write",
        json={
            "user_id": str(user_id),
            "goal_id": str(goal_id),
            "person_id": str(person_id),
            "sequence_index": sequence_index,
            "run_id": str(run_id),
            "angle": angle,
            "hold": hold,
            "capability": capability,
        },
    )
    if response.status_code >= 400:
        raise AGENTS_UNAVAILABLE
