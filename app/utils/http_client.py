"""One shared httpx.AsyncClient, so the whole process reuses one connection pool."""

from __future__ import annotations

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_fixed

from app.core.config import settings
from app.utils.safe_transport import PublicOnlyTransport

_client: httpx.AsyncClient | None = None
_public_web_client: httpx.AsyncClient | None = None

# One retry, short fixed wait: connection-level blips (a dropped connection,
# a slow DNS resolve) are usually gone half a second later - mozn.ai failed
# once with "could not connect" and succeeded instantly on a manual retry
# right after. Deliberately not retrying httpx.HTTPStatusError: a real 4xx/5xx
# response from the site isn't going to change on retry, so retrying it just
# burns budget for nothing. reraise=True so callers still see the original
# httpx exception type, not tenacity's RetryError - _describe() in
# services/research.py branches on the former.
retry_on_transient_connection_error = retry(
    stop=stop_after_attempt(2),
    wait=wait_fixed(0.5),
    retry=retry_if_exception_type(
        (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.RemoteProtocolError)
    ),
    reraise=True,
)


_LIMITS = httpx.Limits(max_connections=20, max_keepalive_connections=10)


def _client_options() -> dict:
    return {
        "timeout": httpx.Timeout(
            # The real deadline is the orchestrator's per-service timeout.
            timeout=settings.service_timeout,
            connect=settings.connect_timeout,
        ),
        "follow_redirects": True,
        "headers": {
            "User-Agent": settings.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    }


def create_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(limits=_LIMITS, **_client_options())


def create_public_web_client() -> httpx.AsyncClient:
    """For URLs a company or a scraped page controls. trust_env=False because
    an environment proxy would get its own transport and skip the checks."""
    return httpx.AsyncClient(
        transport=PublicOnlyTransport(limits=_LIMITS), trust_env=False, **_client_options()
    )


def get_client() -> httpx.AsyncClient:
    """Lazy, so services stay usable outside the FastAPI lifespan."""
    global _client
    if _client is None or _client.is_closed:
        _client = create_client()
    return _client


def get_public_web_client() -> httpx.AsyncClient:
    global _public_web_client
    if _public_web_client is None or _public_web_client.is_closed:
        _public_web_client = create_public_web_client()
    return _public_web_client


async def startup_http_client() -> None:
    get_client()
    get_public_web_client()


async def shutdown_http_client() -> None:
    global _client, _public_web_client
    for client in (_client, _public_web_client):
        if client is not None and not client.is_closed:
            await client.aclose()
    _client = None
    _public_web_client = None
