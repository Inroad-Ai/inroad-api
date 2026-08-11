"""One shared httpx.AsyncClient, so the whole process reuses one connection pool."""

from __future__ import annotations

from typing import Optional

import httpx

from app.core.config import settings

_client: Optional[httpx.AsyncClient] = None


def create_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(
            # The real deadline is the orchestrator's per-service timeout.
            timeout=settings.service_timeout,
            connect=settings.connect_timeout,
        ),
        follow_redirects=True,
        headers={
            "User-Agent": settings.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
        limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
    )


def get_client() -> httpx.AsyncClient:
    """Lazy, so services stay usable outside the FastAPI lifespan."""
    global _client
    if _client is None or _client.is_closed:
        _client = create_client()
    return _client


async def startup_http_client() -> None:
    get_client()


async def shutdown_http_client() -> None:
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None
