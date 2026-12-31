"""One bounded read of a public web page: the body is cut, never the request
trusted. The client the callers pass refuses private addresses on every hop."""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

MAX_BYTES = 2_000_000
TIMEOUT_SECONDS = 8.0
FETCH_ERRORS = (
    httpx.HTTPError,
    httpx.InvalidURL,
    httpx.StreamError,
    TimeoutError,
    UnicodeError,
    LookupError,
    ValueError,
)


@dataclass(frozen=True)
class Fetched:
    url: str
    status: int
    headers: httpx.Headers
    text: str
    seconds: float
    # What was read, before it was decoded.
    size: int = 0


def _decode(body: bytes, charset: str | None) -> str:
    try:
        return body.decode(charset or "utf-8", "replace")
    except LookupError:
        # The site names an alphabet Python does not know.
        return body.decode("utf-8", "replace")


async def fetch(client: httpx.AsyncClient, url: str) -> Fetched:
    started = time.perf_counter()
    async with client.stream("GET", url, timeout=TIMEOUT_SECONDS) as response:
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) >= MAX_BYTES:
                break
        return Fetched(
            url=str(response.url),
            status=response.status_code,
            headers=response.headers,
            text=_decode(bytes(body[:MAX_BYTES]), response.charset_encoding),
            seconds=time.perf_counter() - started,
            size=len(body),
        )
