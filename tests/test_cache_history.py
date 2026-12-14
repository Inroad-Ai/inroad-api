"""Cache and history tests.

The load-bearing one is test_second_call_within_ttl_skips_all_http: it counts
calls to the three tools, so "the cache exists" and "the cache actually
prevents work" are different assertions and only the second one passes here.
"""

from __future__ import annotations

import asyncio
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import create_access_token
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
    user = uuid4()
    for domain in ("first.com", "second.com", "third.com"):
        h.add(user, CompanyDossier(domain=domain))

    assert [d.domain for d in h.recent(user)] == [
        "third.com",
        "second.com",
        "first.com",
    ]


async def test_history_is_capped_and_drops_oldest():
    h = RunHistory(limit=3)
    user = uuid4()
    for i in range(5):
        h.add(user, CompanyDossier(domain=f"site{i}.com"))

    assert len(h) == 3
    assert [d.domain for d in h.recent(user)] == [
        "site4.com",
        "site3.com",
        "site2.com",
    ]


async def test_history_recent_returns_a_copy():
    h = RunHistory(limit=5)
    user = uuid4()
    h.add(user, CompanyDossier(domain="acme.com"))
    h.recent(user).clear()
    assert len(h) == 1


async def test_history_caps_each_user_separately():
    h = RunHistory(limit=2)
    alice, bob = uuid4(), uuid4()
    for i in range(2):
        h.add(alice, CompanyDossier(domain=f"alice{i}.com"))
        h.add(bob, CompanyDossier(domain=f"bob{i}.com"))

    assert len(h.recent(alice)) == 2
    assert len(h.recent(bob)) == 2


async def test_one_users_runs_are_invisible_to_another():
    h = RunHistory(limit=10)
    alice, bob = uuid4(), uuid4()
    h.add(alice, CompanyDossier(domain="alice.com"))
    h.add(bob, CompanyDossier(domain="bob.com"))

    assert [d.domain for d in h.recent(alice)] == ["alice.com"]
    assert [d.domain for d in h.recent(bob)] == ["bob.com"]
    assert h.recent(uuid4()) == []


async def test_unattributed_runs_are_readable_by_no_user():
    h = RunHistory(limit=10)
    h.add(None, CompanyDossier(domain="anonymous.com"))

    assert h.recent(uuid4()) == []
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
    assert history.recent(None)[0].from_cache is False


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


async def test_partial_cache_only_refetches_the_failed_source(monkeypatch):
    """The bug this guards against: a previous run's homepage and news
    succeeded, only hiring failed. Re-researching must reuse the two good
    answers instead of re-fetching everything, and the retried source must
    actually run rather than being served the same stale failure."""
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    calls = counting_tools(monkeypatch)

    cache.set(
        "acme.com",
        CompanyDossier(
            domain="acme.com",
            homepage=homepage_stub(),
            news=NewsResult(query="acme.com", count=0, items=[]),
            hiring=None,
            errors={"hiring": "could not connect"},
            partial=True,
        ),
    )

    result = await research.run_research("acme.com")

    assert calls == {"homepage": 0, "news": 0, "hiring": 1}
    assert result.homepage.title == "Acme"
    assert result.hiring is not None
    assert result.hiring.source == "greenhouse"
    assert result.partial is False
    assert result.from_cache is False


async def test_partial_cache_with_only_a_profile_failure_refetches_nothing(monkeypatch):
    """homepage/news/hiring all succeeded last time; only profile synthesis
    failed. Retrying must skip every HTTP tool entirely and only re-attempt
    synthesis."""
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    calls = counting_tools(monkeypatch)

    cache.set(
        "acme.com",
        CompanyDossier(
            domain="acme.com",
            homepage=homepage_stub(),
            news=NewsResult(query="acme.com", count=0, items=[]),
            hiring=HiringResult(is_hiring=True, open_roles=3, source="greenhouse"),
            errors={"profile": "llm blew up"},
            partial=True,
        ),
    )

    from app.core.llm.base import BaseLLMProvider, SchemaT
    from app.schemas.dossier import CompanyProfile

    class FakeProvider(BaseLLMProvider):
        async def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
            return CompanyProfile(what_it_does="Builds rockets.")

    result = await research.run_research("acme.com", provider=FakeProvider())

    assert calls == {"homepage": 0, "news": 0, "hiring": 0}
    assert result.profile is not None
    assert result.partial is False


async def test_partial_cache_still_partial_when_the_retry_fails_again(monkeypatch):
    async def fake_homepage(domain, client=None):
        return homepage_stub()

    async def fake_news(domain, client=None):
        return NewsResult(query=domain, count=0, items=[])

    async def still_failing_hiring(domain, client=None):
        raise RuntimeError("still down")

    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    monkeypatch.setattr(research, "fetch_homepage", fake_homepage)
    monkeypatch.setattr(research, "fetch_news", fake_news)
    monkeypatch.setattr(research, "check_hiring", still_failing_hiring)

    cache.set(
        "acme.com",
        CompanyDossier(
            domain="acme.com",
            homepage=homepage_stub(),
            news=NewsResult(query="acme.com", count=0, items=[]),
            hiring=None,
            errors={"hiring": "could not connect"},
            partial=True,
        ),
    )

    result = await research.run_research("acme.com")

    assert result.hiring is None
    assert "hiring" in result.errors
    assert result.partial is True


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


def caller() -> tuple[UUID, dict[str, str]]:
    user_id = uuid4()
    return user_id, {"Authorization": f"Bearer {create_access_token(user_id)}"}


def run_domain(domain: str, user_id: UUID) -> None:
    """Populates cache/history the way a real run always has. Not routed
    through TestClient: POST /api/companies/research now also writes to
    Postgres via get_db, and this suite - like the rest of this codebase -
    never drives a DB-writing route through the ASGI test transport (see
    db_session's docstring in conftest.py for why)."""
    asyncio.run(research.run_research(domain, user_id=user_id))


def test_history_endpoint_returns_recent_runs_newest_first(monkeypatch):
    """Sync test on purpose: TestClient drives the app's real lifespan."""
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    counting_tools(monkeypatch)

    from app.main import app

    user_id, headers = caller()

    with TestClient(app) as client:
        assert client.get("/api/research/history", headers=headers).json() == []

        run_domain("first.com", user_id)
        run_domain("second.com", user_id)

        response = client.get("/api/research/history", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert [row["domain"] for row in body] == ["second.com", "first.com"]
    assert body[0]["from_cache"] is False
    assert "homepage" in body[0]


def test_history_endpoint_rejects_an_unauthenticated_caller(monkeypatch):
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    counting_tools(monkeypatch)

    from app.main import app

    user_id, _ = caller()
    run_domain("acme.com", user_id)

    with TestClient(app) as client:
        assert client.get("/api/research/history").status_code == 401
        assert (
            client.get(
                "/api/research/history", headers={"Authorization": "Bearer nonsense"}
            ).status_code
            == 401
        )


def test_history_endpoint_never_shows_another_users_runs(monkeypatch):
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    counting_tools(monkeypatch)

    from app.main import app

    alice_id, alice = caller()
    bob_id, bob = caller()
    run_domain("alice-only.com", alice_id)
    run_domain("bob-only.com", bob_id)

    with TestClient(app) as client:
        alice_body = client.get("/api/research/history", headers=alice).json()
        bob_body = client.get("/api/research/history", headers=bob).json()

    assert [row["domain"] for row in alice_body] == ["alice-only.com"]
    assert [row["domain"] for row in bob_body] == ["bob-only.com"]


def test_history_endpoint_respects_the_cap(monkeypatch):
    monkeypatch.setattr(settings, "history_limit", 2)
    monkeypatch.setattr(settings, "cache_ttl_seconds", 3600)
    counting_tools(monkeypatch)

    from app.main import app

    user_id, headers = caller()

    with TestClient(app) as client:
        for i in range(4):
            run_domain(f"site{i}.com", user_id)
        body = client.get("/api/research/history", headers=headers).json()

    assert [row["domain"] for row in body] == ["site3.com", "site2.com"]


def test_cors_headers_allow_the_configured_origin():
    from app.main import app

    with TestClient(app) as client:
        response = client.get(
            "/api/research/history", headers={"Origin": settings.allowed_origins[0]}
        )

    assert response.headers["access-control-allow-origin"] == settings.allowed_origins[0]
