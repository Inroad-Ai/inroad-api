"""Reads from the other services' admin endpoints, signed as inroad-admin.

A peer that fails never turns into zeros: the caller gets None plus a
PeerState saying what happened and when.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import httpx

from app.admin_panel.schemas import PeerState
from app.core.settings import settings
from app.services.admin.service_client import AdminPeerClient, AdminPeerError

ADMIN_SCOPE = "admin:read"
ADMIN_WRITE_SCOPE = "admin:write"

_PEERS = {
    "inroad-sourcing": lambda: settings.sourcing_base_url,
    "inroad-intelligence": lambda: settings.intelligence_base_url,
    "inroad-agents": lambda: settings.agents_base_url,
}


def base_url(service: str) -> str:
    return _PEERS[service]()


def _state(service: str, exc: AdminPeerError) -> PeerState:
    now = datetime.now(UTC)
    if exc.code in {"admin_peer_not_configured", "admin_service_auth_unavailable"}:
        return PeerState(service=service, state="not_configured", checked_at=now, detail=exc.code)
    if exc.status_code in {401, 403}:
        return PeerState(service=service, state="forbidden", checked_at=now, detail="refused")
    return PeerState(
        service=service, state="unavailable", checked_at=now, detail=f"status {exc.status_code}"
    )


async def call(
    service: str,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    actor_id: str | None = None,
    reason: str | None = None,
    scope: str = ADMIN_SCOPE,
) -> tuple[Any | None, PeerState]:
    try:
        client = AdminPeerClient(base_url=base_url(service), audience=service)
        body = await client.request(
            method,
            path,
            scope=scope,
            params={k: v for k, v in (params or {}).items() if v is not None} or None,
            json_body=json_body,
            actor_id=actor_id,
            reason=reason,
        )
    except AdminPeerError as exc:
        return None, _state(service, exc)
    return body, PeerState(service=service, state="ok", checked_at=datetime.now(UTC))


async def probe(service: str, path: str) -> tuple[dict[str, Any] | None, int | None, PeerState]:
    """Unsigned liveness or readiness check, with its latency."""
    url = base_url(service)
    now = datetime.now(UTC)
    if not url:
        return None, None, PeerState(service=service, state="not_configured", checked_at=now)
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False) as client:
            response = await client.get(url.rstrip("/") + path)
    except httpx.HTTPError as exc:
        detail = "no answer within 5 s" if isinstance(exc, httpx.TimeoutException) else "refused"
        return (
            None,
            None,
            PeerState(service=service, state="unavailable", checked_at=now, detail=detail),
        )
    latency = int((time.perf_counter() - started) * 1000)
    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code >= 400 and response.status_code != 503:
        state = PeerState(
            service=service,
            state="unavailable",
            checked_at=now,
            detail=f"status {response.status_code}",
        )
        return body if isinstance(body, dict) else None, latency, state
    return (
        body if isinstance(body, dict) else None,
        latency,
        PeerState(service=service, state="ok", checked_at=now),
    )
