"""The parts of olostep_client.py with actual logic: pulling the right field
out of Olostep's response shape and failing loudly when it's missing or
malformed. Same MockTransport pattern as the other tool tests."""

from __future__ import annotations

import httpx
import pytest

from app.services.olostep_client import OlostepError, scrape, search

pytestmark = pytest.mark.asyncio


def client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_scrape_returns_markdown_content():
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/scrapes"
        assert request.headers["authorization"].startswith("Bearer ")
        return httpx.Response(200, json={"result": {"markdown_content": "# Acme"}})

    async with client_for(handler) as client:
        assert await scrape("https://acme.com", client) == "# Acme"


async def test_scrape_raises_on_missing_content():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": {"markdown_content": None}})

    async with client_for(handler) as client:
        with pytest.raises(OlostepError):
            await scrape("https://acme.com", client)


async def test_scrape_raises_on_server_error():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    async with client_for(handler) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await scrape("https://acme.com", client)


async def test_search_parses_the_json_encoded_result_string():
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/searches"
        return httpx.Response(
            200,
            json={
                "result": {
                    "json_content": (
                        '{"links": ['
                        '{"url": "https://indeed.com/cmp/Acme", "title": "Acme Careers", '
                        '"description": "Acme is hiring"}, '
                        '{"url": "https://other.example"}]}'
                    )
                }
            },
        )

    async with client_for(handler) as client:
        hits = await search("Acme jobs site:indeed.com", client)

    assert [hit.url for hit in hits] == ["https://indeed.com/cmp/Acme", "https://other.example"]
    assert hits[0].title == "Acme Careers"
    assert hits[0].description == "Acme is hiring"
    assert hits[1].title is None


async def test_search_raises_on_malformed_json_content():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": {"json_content": "not json"}})

    async with client_for(handler) as client:
        with pytest.raises(OlostepError):
            await search("Acme jobs", client)


async def test_search_raises_when_result_missing():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": {}})

    async with client_for(handler) as client:
        with pytest.raises(OlostepError):
            await search("Acme jobs", client)
