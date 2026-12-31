"""What the website report tells a founder to fix."""

from __future__ import annotations

import httpx
import pytest

from app.pipelines.founder_customers.services import site_check

GOOD = """<html lang="en"><head><title>Fernlight, replays for support teams</title>
<meta name="description" content="Watch what buyers saw before they wrote to support, then fix it.">
<meta name="viewport" content="width=device-width">
<meta property="og:image" content="https://f.example/s.png">
<script type="application/ld+json">{"@type": "Organization", "name": "Fernlight"}</script></head>
<body><h1>Replays</h1><a href="/start">Get started</a><a href="/contact">Contact</a>
<a href="/privacy">Privacy</a><a href="https://x.com/fernlight">X</a>""" + ("words " * 80)


def _site(home: str, files: dict[str, httpx.Response] | None = None) -> httpx.AsyncClient:
    def handle(request: httpx.Request) -> httpx.Response:
        if answer := (files or {}).get(request.url.path):
            return answer
        if request.url.path in ("/robots.txt", "/sitemap.xml", "/llms.txt"):
            return httpx.Response(404)
        return httpx.Response(200, text=home, headers={"content-type": "text/html"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handle))


async def _failed(home: str, files=None) -> set[str]:
    async with _site(home, files) as client:
        found = await site_check.check("https://f.example/", client)
    assert found.status == "done"
    return {f.id for f in found.findings if not f.passed and f.area in ("buy", "found")}


async def test_a_good_page_misses_only_the_files_it_does_not_have():
    assert await _failed(GOOD) == {"sitemap", "llms"}
    files = {
        "/sitemap.xml": httpx.Response(200, text="<urlset/>", headers={"content-type": "text/xml"}),
        "/llms.txt": httpx.Response(200, text="# F", headers={"content-type": "text/plain"}),
    }
    assert await _failed(GOOD, files) == set()


async def test_an_empty_page_says_what_is_missing():
    assert await _failed("<html><body>Hello</body></html>") == {
        "action", "contact", "phone", "share", "social", "privacy", "title", "description",
        "ai_pages", "heading", "sitemap", "structured", "llms",
    }  # fmt: skip


async def test_a_home_page_sent_for_every_address_is_not_a_sitemap():
    page = httpx.Response(200, text=GOOD, headers={"content-type": "text/html"})
    assert "sitemap" in await _failed(GOOD, {"/sitemap.xml": page})


async def test_the_report_shows_the_site_as_a_search_result():
    async with _site(GOOD) as client:
        found = await site_check.check("https://f.example/", client)
    assert found.lookup is not None
    assert found.lookup.title == "Fernlight, replays for support teams"
    assert found.lookup.share_image == "https://f.example/s.png" and found.lookup.language == "en"
    assert found.pages[0].title == found.lookup.title and (found.pages[0].words or 0) > 80


@pytest.mark.parametrize("charset", ["not-a-charset", "utf-8"])
async def test_an_unknown_alphabet_does_not_break_the_check(charset):
    page = httpx.Response(
        200, content=GOOD.encode(), headers={"content-type": f"text/html; charset={charset}"}
    )
    async with _site(GOOD, {"/": page}) as client:
        assert (await site_check.check("https://f.example/", client)).status == "done"
