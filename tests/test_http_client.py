"""retry_on_transient_connection_error: one retry on a connection-level
failure, none on a real HTTP response - mozn.ai failed once with a connect
error and succeeded instantly on a manual retry seconds later, which is
exactly the case this exists for."""

from __future__ import annotations

import httpx
import pytest

from app.schemas.dossier import HomepageResult, NewsResult
from app.services.homepage import fetch_homepage
from app.services.news import fetch_news
from app.utils.http_client import retry_on_transient_connection_error

pytestmark = pytest.mark.asyncio


def client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_retries_once_on_a_connection_error_then_succeeds():
    calls = 0

    @retry_on_transient_connection_error
    async def flaky():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("dropped")
        return "ok"

    assert await flaky() == "ok"
    assert calls == 2


async def test_gives_up_after_two_failed_attempts():
    calls = 0

    @retry_on_transient_connection_error
    async def always_flaky():
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("still down")

    with pytest.raises(httpx.ConnectError):
        await always_flaky()
    assert calls == 2


async def test_does_not_retry_a_real_http_status_error():
    calls = 0

    @retry_on_transient_connection_error
    async def bad_response():
        nonlocal calls
        calls += 1
        request = httpx.Request("GET", "https://acme.com")
        response = httpx.Response(500, request=request)
        raise httpx.HTTPStatusError("server error", request=request, response=response)

    with pytest.raises(httpx.HTTPStatusError):
        await bad_response()
    assert calls == 1


async def test_fetch_homepage_recovers_from_one_dropped_connection():
    attempts = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("dropped")
        return httpx.Response(200, text="<html><head><title>Acme</title></head></html>")

    async with client_for(handler) as client:
        result = await fetch_homepage("acme.com", client)

    assert isinstance(result, HomepageResult)
    assert result.title == "Acme"
    assert attempts == 2


async def test_fetch_news_recovers_from_one_dropped_connection():
    attempts = 0
    empty_rss = '<?xml version="1.0"?><rss><channel></channel></rss>'

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("dropped")
        return httpx.Response(200, text=empty_rss)

    async with client_for(handler) as client:
        result = await fetch_news("acme.com", client)

    assert isinstance(result, NewsResult)
    assert attempts == 2
