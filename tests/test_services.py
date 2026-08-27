"""Unit tests per tool: one happy path, one slow case, one failing case each.

Every test drives a real httpx.AsyncClient over a MockTransport, so the
service code under test is exercised exactly as it runs in production - only
the socket is fake.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.core.llm.base import BaseLLMProvider, SchemaT
from app.schemas.dossier import HiringResult, HomepageResult, NewsResult
from app.services.hiring import check_hiring, enrich_careers_page_roles
from app.services.homepage import fetch_homepage
from app.services.news import fetch_news
from app.utils.domain import (
    company_name,
    company_slug,
    is_valid_domain,
    normalize_domain,
)

pytestmark = pytest.mark.asyncio


HOMEPAGE_HTML = """
<html><head>
  <title>  Acme Inc — Rockets for everyone  </title>
  <meta name="description" content="We build rockets.">
  <script>var tracking = 'ignore me';</script>
</head><body>
  <h1>Rockets for everyone</h1>
  <h2>Built by engineers</h2>
  <p>One two three four five.</p>
</body></html>
"""

NEWS_RSS = """<?xml version="1.0"?>
<rss version="2.0"><channel>
  <item>
    <title>Acme raises $50M</title>
    <link>https://news.example/acme-raise</link>
    <source url="https://example.com">Example Times</source>
    <pubDate>Tue, 04 Aug 2026 09:00:00 GMT</pubDate>
  </item>
  <item>
    <title>Acme launches rocket</title>
    <link>https://news.example/acme-launch</link>
    <source url="https://example.com">Example Times</source>
    <pubDate>Mon, 03 Aug 2026 09:00:00 GMT</pubDate>
  </item>
</channel></rss>
"""


def client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)


# --------------------------------------------------------------------------
# domain helpers
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("stripe.com", "stripe.com"),
        ("https://WWW.Stripe.com/pricing?x=1", "stripe.com"),
        ("  http://acme.co.uk/  ", "acme.co.uk"),
    ],
)
async def test_normalize_domain(raw, expected):
    assert normalize_domain(raw) == expected


async def test_domain_validation_and_naming():
    assert is_valid_domain("stripe.com")
    assert not is_valid_domain("not a domain")
    assert not is_valid_domain("localhost")
    assert company_slug("my-startup.co.uk") == "my-startup"
    assert company_name("my-startup.co.uk") == "My Startup"


# --------------------------------------------------------------------------
# homepage
# --------------------------------------------------------------------------


async def test_fetch_homepage_parses_title_description_and_headings():
    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://acme.com/"
        return httpx.Response(200, html=HOMEPAGE_HTML)

    async with client_for(handler) as client:
        result = await fetch_homepage("acme.com", client)

    assert isinstance(result, HomepageResult)
    assert result.title == "Acme Inc — Rockets for everyone"
    assert result.description == "We build rockets."
    assert result.headings == ["Rockets for everyone", "Built by engineers"]
    assert result.status_code == 200
    assert result.word_count > 0
    # <script> contents must not leak into the text we count or show.
    assert "tracking" not in " ".join(result.headings)


async def test_fetch_homepage_dedupes_repeated_headings():
    html = """
    <html><head><title>Acme</title></head><body>
      <nav><h2>Bank on your terms</h2></nav>
      <main><h1>Bank on your terms</h1><h2>All you need, in one app</h2></main>
      <footer><h2>Bank on your terms</h2></footer>
    </body></html>
    """

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, html=html)

    async with client_for(handler) as client:
        result = await fetch_homepage("acme.com", client)

    assert result.headings == ["Bank on your terms", "All you need, in one app"]


async def test_fetch_homepage_raises_on_server_error():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    async with client_for(handler) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await fetch_homepage("acme.com", client)


async def test_fetch_homepage_slow_site_is_cut_off_by_caller_timeout():
    """The service itself has no deadline; the caller imposes one."""

    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200, html=HOMEPAGE_HTML)

    async with client_for(handler) as client:
        with pytest.raises((TimeoutError, asyncio.TimeoutError)):
            async with asyncio.timeout(0.05):
                await fetch_homepage("slow.com", client)


# --------------------------------------------------------------------------
# news
# --------------------------------------------------------------------------


def news_handler(rss: str, hn_hits: list[dict] | None = None, gdelt_articles=None):
    """fetch_news fans out to Google News (primary + a regional site:
    restricted query), HN, and GDELT concurrently, so every news test's mock
    has to answer all three hosts - HN/GDELT default to no results, since
    most of these tests are only exercising the primary Google/RSS side.
    Both Google queries share a host, so they both get `rss` here; tests
    that care about the regional-only query differentiate on `site:` in the
    query string instead."""

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "hn.algolia.com" in url:
            return httpx.Response(200, json={"hits": hn_hits or []})
        if "gdeltproject.org" in url:
            return httpx.Response(200, json={"articles": gdelt_articles or []})
        return httpx.Response(200, text=rss)

    return handler


async def test_fetch_news_parses_rss_items():
    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "hn.algolia.com" in url:
            return httpx.Response(200, json={"hits": []})
        if "gdeltproject.org" in url:
            return httpx.Response(200, json={"articles": []})
        assert "news.google.com" in url
        assert "Acme" in httpx.URL(url).params["q"]
        return httpx.Response(200, text=NEWS_RSS)

    async with client_for(handler) as client:
        result = await fetch_news("acme.com", client)

    assert isinstance(result, NewsResult)
    assert result.count == 2
    assert result.items[0].title == "Acme raises $50M"
    assert result.items[0].source == "Example Times"
    assert result.items[0].link == "https://news.example/acme-raise"


async def test_fetch_news_includes_hn_discussions():
    hn_hits = [
        {
            "title": "Show HN: Acme, a rockets startup",
            "objectID": "12345",
            "created_at": "2026-08-05T09:00:00.000Z",
        }
    ]

    async with client_for(news_handler(NEWS_RSS, hn_hits=hn_hits)) as client:
        result = await fetch_news("acme.com", client)

    hn_item = next(item for item in result.items if item.source == "Hacker News")
    assert hn_item.title == "Show HN: Acme, a rockets startup"
    assert hn_item.link == "https://news.ycombinator.com/item?id=12345"
    # Newer than both RSS items (04 and 03 Aug), so it sorts first.
    assert result.items[0] is hn_item


async def test_fetch_news_drops_an_hn_result_that_never_names_the_company():
    """Found via live testing against posthog.com: Algolia's HN search is
    typo-tolerant, not exact-match, and fuzzy-matched "PostHog" to unrelated
    "PostgreSQL" posts - none of which named PostHog anywhere in the title."""
    hn_hits = [
        {
            "title": "Show HN: Acme, a rockets startup",
            "objectID": "1",
            "created_at": "2026-08-05T09:00:00.000Z",
        },
        {
            "title": "Postgres Sharding",
            "objectID": "2",
            "created_at": "2026-08-06T09:00:00.000Z",
        },
    ]

    async with client_for(news_handler(NEWS_RSS, hn_hits=hn_hits)) as client:
        result = await fetch_news("acme.com", client)

    assert all("Postgres" not in item.title for item in result.items)
    assert any(item.title == "Show HN: Acme, a rockets startup" for item in result.items)


async def test_fetch_news_includes_gdelt_articles():
    gdelt_articles = [
        {
            "title": "Acme expands to new markets",
            "url": "https://outlet.example/acme-expands",
            "domain": "outlet.example",
            "seendate": "20260805T090000Z",
        }
    ]

    async with client_for(news_handler(NEWS_RSS, gdelt_articles=gdelt_articles)) as client:
        result = await fetch_news("acme.com", client)

    gdelt_item = next(item for item in result.items if item.source == "outlet.example")
    assert gdelt_item.title == "Acme expands to new markets"
    # Newer than both RSS items (04 and 03 Aug), so it sorts first.
    assert result.items[0] is gdelt_item


async def test_fetch_news_includes_regional_outlet_results():
    """The regional query is a second, site:-restricted Google request - a
    title that only that query returns must still make it into the result."""

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "hn.algolia.com" in url:
            return httpx.Response(200, json={"hits": []})
        if "gdeltproject.org" in url:
            return httpx.Response(200, json={"articles": []})
        query = httpx.URL(url).params["q"]
        if "site:" in query:
            regional_rss = """<?xml version="1.0"?>
            <rss version="2.0"><channel>
              <item>
                <title>Acme covered by regional outlet</title>
                <link>https://zawya.com/acme-covered</link>
                <pubDate>Wed, 05 Aug 2026 09:00:00 GMT</pubDate>
              </item>
            </channel></rss>
            """
            return httpx.Response(200, text=regional_rss)
        return httpx.Response(200, text=NEWS_RSS)

    async with client_for(handler) as client:
        result = await fetch_news("acme.com", client)

    assert any(item.title == "Acme covered by regional outlet" for item in result.items)
    # Newer than both plain RSS items (04 and 03 Aug), so it sorts first.
    assert result.items[0].title == "Acme covered by regional outlet"


async def test_fetch_news_survives_a_broken_hn_response():
    """Algolia being down or returning garbage must not take out the whole
    news fetch - Google News is the primary source, HN is a bonus."""

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "hn.algolia.com" in url:
            return httpx.Response(500, text="internal error")
        if "gdeltproject.org" in url:
            return httpx.Response(200, json={"articles": []})
        return httpx.Response(200, text=NEWS_RSS)

    async with client_for(handler) as client:
        result = await fetch_news("acme.com", client)

    assert result.count == 2
    assert all(item.source != "Hacker News" for item in result.items)


async def test_fetch_news_survives_a_broken_gdelt_response():
    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "hn.algolia.com" in url:
            return httpx.Response(200, json={"hits": []})
        if "gdeltproject.org" in url:
            return httpx.Response(503, text="internal error")
        return httpx.Response(200, text=NEWS_RSS)

    async with client_for(handler) as client:
        result = await fetch_news("acme.com", client)

    assert result.count == 2


async def test_fetch_news_picks_gcc_outlets_for_a_qatari_domain():
    seen_queries: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "hn.algolia.com" in url:
            return httpx.Response(200, json={"hits": []})
        if "gdeltproject.org" in url:
            return httpx.Response(200, json={"articles": []})
        query = httpx.URL(url).params["q"]
        if "site:" in query:
            seen_queries.append(query)
        return httpx.Response(200, text=NEWS_RSS)

    async with client_for(handler) as client:
        await fetch_news("acme.qa", client)

    assert len(seen_queries) == 1
    assert "zawya.com" in seen_queries[0]
    assert "techcrunch.com" not in seen_queries[0]


async def test_fetch_news_sorts_newest_first_regardless_of_feed_order():
    """Google's own ordering blends relevance with recency - a stale item
    ranking first must not survive into the front of what we return."""
    rss = """<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <item>
        <title>Acme: old but highly relevant</title>
        <link>https://news.example/old</link>
        <pubDate>Mon, 03 Aug 2020 09:00:00 GMT</pubDate>
      </item>
      <item>
        <title>Acme: new announcement</title>
        <link>https://news.example/new</link>
        <pubDate>Tue, 04 Aug 2026 09:00:00 GMT</pubDate>
      </item>
    </channel></rss>
    """

    async with client_for(news_handler(rss)) as client:
        result = await fetch_news("acme.com", client)

    assert [item.title for item in result.items] == [
        "Acme: new announcement",
        "Acme: old but highly relevant",
    ]


async def test_fetch_news_keeps_undated_items_but_sorts_them_last():
    rss = """<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <item>
        <title>Acme: no date given</title>
        <link>https://news.example/undated</link>
      </item>
      <item>
        <title>Acme: dated story</title>
        <link>https://news.example/dated</link>
        <pubDate>Tue, 04 Aug 2026 09:00:00 GMT</pubDate>
      </item>
    </channel></rss>
    """

    async with client_for(news_handler(rss)) as client:
        result = await fetch_news("acme.com", client)

    assert [item.title for item in result.items] == ["Acme: dated story", "Acme: no date given"]


async def test_fetch_news_drops_a_syndicated_repeat_of_the_same_title():
    rss = """<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <item>
        <title>Acme raises $50M</title>
        <link>https://outlet-a.example/acme-raise</link>
        <pubDate>Tue, 04 Aug 2026 09:00:00 GMT</pubDate>
      </item>
      <item>
        <title>Acme raises $50M</title>
        <link>https://outlet-b.example/acme-raise</link>
        <pubDate>Tue, 04 Aug 2026 08:00:00 GMT</pubDate>
      </item>
    </channel></rss>
    """

    async with client_for(news_handler(rss)) as client:
        result = await fetch_news("acme.com", client)

    assert result.count == 1
    assert result.items[0].link == "https://outlet-a.example/acme-raise"


async def test_fetch_news_respects_max_items(monkeypatch):
    from app.core.config import settings as live_settings

    monkeypatch.setattr(live_settings, "max_news_items", 1)

    async with client_for(news_handler(NEWS_RSS)) as client:
        result = await fetch_news("acme.com", client)

    assert result.count == 1


async def test_fetch_news_raises_on_malformed_xml():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<rss><channel><item>truncated")

    async with client_for(handler) as client:
        # The parser is free to raise whatever its XML library raises; this
        # test only cares that malformed input isn't silently swallowed.
        with pytest.raises(Exception):  # noqa: B017
            await fetch_news("acme.com", client)


async def test_fetch_news_connect_failure_propagates():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host", request=request)

    async with client_for(handler) as client:
        with pytest.raises(httpx.ConnectError):
            await fetch_news("acme.com", client)


# --------------------------------------------------------------------------
# hiring
# --------------------------------------------------------------------------


async def test_check_hiring_prefers_greenhouse():
    async def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if "greenhouse" in host:
            return httpx.Response(
                200,
                json={"jobs": [{"title": "Staff Engineer"}, {"title": "Designer"}]},
            )
        if "lever" in host:
            return httpx.Response(200, json=[{"text": "Lever role"}])
        return httpx.Response(404)

    async with client_for(handler) as client:
        result = await check_hiring("acme.com", client)

    assert isinstance(result, HiringResult)
    assert result.is_hiring is True
    assert result.source == "greenhouse"
    assert result.open_roles == 2
    assert result.sample_roles == ["Staff Engineer", "Designer"]


async def test_check_hiring_keeps_the_company_careers_page_when_an_ats_wins():
    """The roles come from Ashby, but Ashby's careers_url is a board root
    that only resolves if the org serves a hosted board. The page on the
    company's own domain was fetched and answered, so it is kept alongside."""

    async def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if "ashby" in host:
            return httpx.Response(200, json={"jobs": [{"title": "Backend Engineer"}]})
        if host == "acme.com" and request.url.path == "/careers":
            return httpx.Response(200, html="<h1>We are hiring, join our team</h1>")
        return httpx.Response(404)

    async with client_for(handler) as client:
        result = await check_hiring("acme.com", client)

    assert result.source == "ashby"
    assert result.careers_url == "https://jobs.ashbyhq.com/acme"
    assert result.company_careers_url == "https://acme.com/careers"


async def test_check_hiring_leaves_company_careers_url_unset_without_a_careers_page():
    async def handler(request: httpx.Request) -> httpx.Response:
        if "ashby" in request.url.host:
            return httpx.Response(200, json={"jobs": [{"title": "Backend Engineer"}]})
        return httpx.Response(404)

    async with client_for(handler) as client:
        result = await check_hiring("acme.com", client)

    assert result.source == "ashby"
    assert result.company_careers_url is None


async def test_check_hiring_falls_back_to_careers_page():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/careers":
            return httpx.Response(200, html="<h1>We are hiring, join our team</h1>")
        return httpx.Response(404, json={})

    async with client_for(handler) as client:
        result = await check_hiring("acme.com", client)

    assert result.is_hiring is True
    assert result.source == "careers-page"
    # We found a page but never counted roles, so this must stay None, not 0.
    assert result.open_roles is None


async def test_check_hiring_returns_negative_when_nothing_found():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={})

    async with client_for(handler) as client:
        result = await check_hiring("acme.com", client)

    assert result.is_hiring is False
    assert result.source is None


async def test_check_hiring_survives_one_probe_blowing_up():
    """A dead ATS must not cancel the sibling probes - that is the gather contract."""

    async def handler(request: httpx.Request) -> httpx.Response:
        if "greenhouse" in request.url.host:
            raise httpx.ConnectError("greenhouse is down", request=request)
        if "lever" in request.url.host:
            return httpx.Response(200, json=[{"text": "Backend Engineer"}])
        return httpx.Response(404)

    async with client_for(handler) as client:
        result = await check_hiring("acme.com", client)

    assert result.is_hiring is True
    assert result.source == "lever"
    assert result.sample_roles == ["Backend Engineer"]


def _olostep_search_response(urls: list[str]) -> httpx.Response:
    # result.json_content is a JSON-encoded string, matching Olostep's real
    # response shape (confirmed against the live API).
    return httpx.Response(
        200, json={"result": {"json_content": json.dumps({"links": [{"url": u} for u in urls]})}}
    )


async def test_check_hiring_adds_olostep_platforms_alongside_a_primary_source():
    async def handler(request: httpx.Request) -> httpx.Response:
        if "greenhouse" in request.url.host:
            return httpx.Response(200, json={"jobs": [{"title": "Staff Engineer"}]})
        if request.url.host == "api.olostep.com":
            query = json.loads(request.content)["query"]
            if "indeed.com" in query:
                return _olostep_search_response(["https://www.indeed.com/cmp/Acme"])
            return _olostep_search_response(["https://example.com/unrelated"])
        return httpx.Response(404)

    async with client_for(handler) as client:
        result = await check_hiring("acme.com", client)

    assert result.source == "greenhouse"
    assert result.additional_sources == ["indeed"]


async def test_check_hiring_signal_from_olostep_platform_alone():
    """No Greenhouse/Lever/careers-page hit, but Indeed confirms a listing:
    still a hiring signal, just with no role-title source."""

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.olostep.com":
            query = json.loads(request.content)["query"]
            if "indeed.com" in query:
                return _olostep_search_response(["https://www.indeed.com/cmp/Acme"])
            return _olostep_search_response([])
        return httpx.Response(404)

    async with client_for(handler) as client:
        result = await check_hiring("acme.com", client)

    assert result.is_hiring is True
    assert result.source is None
    assert result.additional_sources == ["indeed"]


async def test_check_hiring_probes_ashby():
    async def handler(request: httpx.Request) -> httpx.Response:
        if "ashbyhq" in request.url.host:
            return httpx.Response(
                200, json={"jobs": [{"title": "Support Engineer"}, {"title": "Recruiter"}]}
            )
        return httpx.Response(404, json={})

    async with client_for(handler) as client:
        result = await check_hiring("acme.com", client)

    assert result.source == "ashby"
    assert result.open_roles == 2
    assert result.sample_roles == ["Support Engineer", "Recruiter"]


async def test_check_hiring_prefers_a_real_ats_link_over_the_domain_slug_guess():
    """maze.co shape: the domain-guessed slug ('maze') hits nothing on any
    ATS, but the careers page links jobs.ashbyhq.com/mazedesign - the real
    slug, which should be tried and win."""

    async def handler(request: httpx.Request) -> httpx.Response:
        if "ashbyhq" in request.url.host:
            slug = request.url.path.rsplit("/", 1)[-1]
            if slug == "mazedesign":
                return httpx.Response(200, json={"jobs": [{"title": "Product Engineer"}]})
            return httpx.Response(404, json={})
        if request.url.path == "/careers":
            return httpx.Response(
                200,
                html='<a href="https://jobs.ashbyhq.com/mazedesign">Open roles</a>',
            )
        return httpx.Response(404, json={})

    async with client_for(handler) as client:
        result = await check_hiring("maze.co", client)

    assert result.source == "ashby"
    assert result.careers_url == "https://jobs.ashbyhq.com/mazedesign"
    assert result.sample_roles == ["Product Engineer"]


async def test_check_hiring_falls_back_to_keyword_hit_when_discovered_ats_has_no_jobs():
    async def handler(request: httpx.Request) -> httpx.Response:
        if "ashbyhq" in request.url.host:
            return httpx.Response(404, json={})  # discovered slug turns up nothing
        if request.url.path == "/careers":
            return httpx.Response(
                200,
                html=(
                    "<h1>We are hiring, join our team</h1>"
                    '<a href="https://jobs.ashbyhq.com/mazedesign">Open roles</a>'
                ),
            )
        return httpx.Response(404, json={})

    async with client_for(handler) as client:
        result = await check_hiring("maze.co", client)

    assert result.source == "careers-page"
    assert result.careers_url is not None


async def test_check_hiring_does_not_retry_a_discovered_link_matching_the_primary_source():
    """No point re-probing Greenhouse under the discovered slug when the
    domain-guessed slug already found it there."""
    calls = {"greenhouse": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        if "greenhouse" in request.url.host:
            calls["greenhouse"] += 1
            return httpx.Response(200, json={"jobs": [{"title": "Engineer"}]})
        if request.url.path == "/careers":
            return httpx.Response(
                200, html='<a href="https://boards.greenhouse.io/acme">Careers</a>'
            )
        return httpx.Response(404, json={})

    async with client_for(handler) as client:
        result = await check_hiring("acme.com", client)

    assert result.source == "greenhouse"
    assert calls["greenhouse"] == 1  # not called twice for the same slug


# --------------------------------------------------------------------------
# careers-page role extraction
# --------------------------------------------------------------------------


class FakeProvider(BaseLLMProvider):
    def __init__(self, result):
        self._result = result
        self.prompts: list[str] = []

    async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        self.prompts.append(prompt)
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


CAREERS_PAGE_RESULT = HiringResult(
    is_hiring=True, open_roles=None, source="careers-page", careers_url="https://acme.com/careers"
)


async def test_enrich_careers_page_roles_populates_titles(monkeypatch):
    from app.services.sources import careers_page

    monkeypatch.setattr(
        careers_page,
        "scrape",
        lambda url: _async_return("## Careers\n- Staff Engineer\n- Designer"),
    )
    provider = FakeProvider(careers_page._RoleTitles(titles=["Staff Engineer", "Designer"]))

    result = await enrich_careers_page_roles(CAREERS_PAGE_RESULT, provider)

    assert result.sample_roles == ["Staff Engineer", "Designer"]
    assert result.open_roles == 2
    assert result.source == "careers-page"
    assert "Staff Engineer" in provider.prompts[0]  # scraped page content reaches the prompt


async def test_enrich_careers_page_roles_dedupes_and_caps(monkeypatch):
    from app.services.sources import careers_page

    monkeypatch.setattr(careers_page, "scrape", lambda url: _async_return("page"))
    titles = [f"Engineer {i}" for i in range(20)] + ["engineer 0"]  # case-insensitive dupe
    provider = FakeProvider(careers_page._RoleTitles(titles=titles))

    result = await enrich_careers_page_roles(CAREERS_PAGE_RESULT, provider)

    assert len(result.sample_roles) == 15
    assert result.open_roles == 20  # true count, independent of the display cap


async def test_enrich_careers_page_roles_leaves_result_unchanged_when_nothing_found(monkeypatch):
    from app.services.sources import careers_page

    monkeypatch.setattr(careers_page, "scrape", lambda url: _async_return("no roles here"))
    provider = FakeProvider(careers_page._RoleTitles(titles=[]))

    result = await enrich_careers_page_roles(CAREERS_PAGE_RESULT, provider)

    assert result == CAREERS_PAGE_RESULT


async def _async_return(value):
    return value
