"""Cache and history tests.

The load-bearing one is test_second_call_within_ttl_skips_all_http: it counts
calls to the three tools, so "the cache exists" and "the cache actually
prevents work" are different assertions and only the second one passes here.
"""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.cache import TTLCache, cache
from app.db.history import RunHistory, history
from app.schemas.dossier import CompanyDossier, HiringResult, HomepageResult, NewsResult
from app.services import research

# No module-level asyncio mark here: this file mixes async tests with sync
# TestClient ones, and pytest.ini's asyncio_mode=auto already handles the
# async ones.


def homepage_stub(title: str = "Acme") -> HomepageResult:
    return HomepageResult(
        url="https://acme.com/",
        final_url="https://acme.com/",
        status_code=200,
        title=title,
        word_count=10,
    )


def counting_tools(monkeypatch) -> dict[str, int]:
    """Patch the three tools with fakes that tally how often they were called."""
    calls = {"homepage": 0, "news": 0, "hiring": 0}

    async def fake_homepage(domain, client=None):
        calls["homepage"] += 1
        return homepage_stub()

    async def fake_news(domain, client=None):
        calls["news"] += 1
        return NewsResult(query=domain, count=0, items=[])

    async def fake_hiring(domain, client=None):
        calls["hiring"] += 1
        return HiringResult(is_hiring=True, open_roles=3, source="greenhouse")

    monkeypatch.setattr(research, "fetch_homepage", fake_homepage)
    monkeypatch.setattr(research, "fetch_news", fake_news)
    monkeypatch.setattr(research, "check_hiring", fake_hiring)
    return calls


# --------------------------------------------------------------------------
# TTLCache in isolation
# --------------------------------------------------------------------------


async def test_cache_returns_stored_value_within_ttl():
    c = TTLCache(ttl_seconds=10)
    c.set("acme.com", "value")
    assert c.get("acme.com") == "value"
    assert "acme.com" in c


async def test_cache_misses_on_unknown_key():
    assert TTLCache(ttl_seconds=10).get("nope.com") is None


async def test_cache_expires_and_evicts_stale_entry():
    c = TTLCache(ttl_seconds=0.05)
    c.set("acme.com", "value")
    assert len(c) == 1

    await asyncio.sleep(0.08)

    assert c.get("acme.com") is None
    # get() must purge on the way out, not just report a miss.
    assert len(c) == 0


async def test_cache_reads_live_setting_when_no_explicit_ttl(monkeypatch):
    monkeypatch.setattr(settings, "cache_ttl_seconds", 0.05)
    c = TTLCache()
    c.set("acme.com", "value")
    await asyncio.sleep(0.08)
    assert c.get("acme.com") is None


# --------------------------------------------------------------------------
# RunHistory in isolation
# --------------------------------------------------------------------------


async def test_history_is_newest_first():
    h = RunHistory(limit=10)
    for domain in ("first.com", "second.com", "third.com"):
        h.add(CompanyDossier(domain=domain))

    assert [d.domain for d in h.recent()] == ["third.com", "second.com", "first.com"]


async def test_history_is_capped_and_drops_oldest():
    h = RunHistory(limit=3)
    for i in range(5):
        h.add(CompanyDossier(domain=f"site{i}.com"))

    assert len(h) == 3
    assert [d.domain for d in h.recent()] == ["site4.com", "site3.com", "site2.com"]


async def test_history_recent_returns_a_copy():
    h = RunHistory(limit=5)
    h.add(CompanyDossier(domain="acme.com"))
    h.recent().clear()
    assert len(h) == 1


# --------------------------------------------------------------------------
# The integration that matters
# --------------------------------------------------------------------------


async def test_second_call_within_ttl_skips_all_http(monkeypatch):
    """A cache hit must do no work, not merely return the same answer."""
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    calls = counting_tools(monkeypatch)

    first = await research.run_research("acme.com")
    assert calls == {"homepage": 1, "news": 1, "hiring": 1}
    assert first.from_cache is False

    second = await research.run_research("acme.com")

    # The whole point: still one call each, not two.
    assert calls == {"homepage": 1, "news": 1, "hiring": 1}
    assert second.from_cache is True
    assert second.elapsed_ms < 50
    assert second.homepage is not None
    assert second.homepage.title == first.homepage.title


async def test_cache_hit_does_not_corrupt_the_stored_dossier(monkeypatch):
    """from_cache is set on a copy; the cached object must stay False."""
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    counting_tools(monkeypatch)

    await research.run_research("acme.com")
    await research.run_research("acme.com")

    assert cache.get("acme.com").from_cache is False
    assert history.recent()[0].from_cache is False


async def test_different_domains_are_cached_separately(monkeypatch):
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    calls = counting_tools(monkeypatch)

    await research.run_research("acme.com")
    await research.run_research("other.com")

    assert calls["homepage"] == 2
    assert len(history) == 2


async def test_expired_entry_triggers_a_real_refetch(monkeypatch):
    monkeypatch.setattr(settings, "cache_ttl_seconds", 0.05)
    calls = counting_tools(monkeypatch)

    await research.run_research("acme.com")
    await asyncio.sleep(0.08)
    refetched = await research.run_research("acme.com")

    assert calls["homepage"] == 2
    assert refetched.from_cache is False


async def test_use_cache_false_bypasses_the_cache(monkeypatch):
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    calls = counting_tools(monkeypatch)

    await research.run_research("acme.com")
    forced = await research.run_research("acme.com", use_cache=False)

    assert calls["homepage"] == 2
    assert forced.from_cache is False


async def test_cache_hits_do_not_add_history_entries(monkeypatch):
    """Three requests, one actual run: history should show one row, not three."""
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    counting_tools(monkeypatch)

    for _ in range(3):
        await research.run_research("acme.com")

    assert len(history) == 1


# --------------------------------------------------------------------------
# HTTP surface
# --------------------------------------------------------------------------


def test_history_endpoint_returns_recent_runs_newest_first(monkeypatch):
    """Sync test on purpose: TestClient drives the app's real lifespan."""
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    counting_tools(monkeypatch)

    from app.main import app

    with TestClient(app) as client:
        assert client.get("/api/research/history").json() == []

        client.get("/api/research", params={"domain": "first.com"})
        client.get("/api/research", params={"domain": "second.com"})

        response = client.get("/api/research/history")

    assert response.status_code == 200
    body = response.json()
    assert [row["domain"] for row in body] == ["second.com", "first.com"]
    assert body[0]["from_cache"] is False
    assert "homepage" in body[0]


def test_history_endpoint_respects_the_cap(monkeypatch):
    monkeypatch.setattr(settings, "history_limit", 2)
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    counting_tools(monkeypatch)

    from app.main import app

    with TestClient(app) as client:
        for i in range(4):
            client.get("/api/research", params={"domain": f"site{i}.com"})
        body = client.get("/api/research/history").json()

    assert [row["domain"] for row in body] == ["site3.com", "site2.com"]


def test_research_endpoint_reports_from_cache_on_repeat(monkeypatch):
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    calls = counting_tools(monkeypatch)

    from app.main import app

    with TestClient(app) as client:
        first = client.get("/api/research", params={"domain": "acme.com"}).json()
        second = client.get("/api/research", params={"domain": "acme.com"}).json()

    assert first["from_cache"] is False
    assert second["from_cache"] is True
    assert calls["homepage"] == 1


def test_cors_headers_allow_the_configured_origin():
    from app.main import app

    with TestClient(app) as client:
        response = client.get(
            "/api/research/history", headers={"Origin": settings.allowed_origin}
        )

    assert response.headers["access-control-allow-origin"] == settings.allowed_origin
