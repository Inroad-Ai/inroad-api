"""One shared httpx.AsyncClient for the whole process.

A single client means one connection pool and one place to set timeouts,
headers and redirect policy. Creating a client per request would throw away
keep-alive connections and is the most common cause of "why is my async code
not faster" in this kind of fan-out.
"""

from __future__ import annotations

from typing import Optional

import httpx

from app.core.config import settings

_client: Optional[httpx.AsyncClient] = None


def create_client() -> httpx.AsyncClient:
    """Build a configured client. Tests use this to wrap a MockTransport."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(
            # Generous read budget: the real deadline is the per-service
            # asyncio.timeout() in the orchestrator. Connect is kept short so a
            # dead host fails fast rather than burning the whole slot.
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
    """Return the process-wide client, creating it lazily if needed.

    Lazy creation keeps services usable from tests and scripts that never run
    the FastAPI lifespan.
    """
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
