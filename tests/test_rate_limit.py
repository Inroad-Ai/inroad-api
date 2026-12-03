"""Request limits: the counter logic, the client address behind proxies, the
Redis store against a fake pipeline, and the 429 the routes return."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core import rate_limit
from app.core.errors import AppError
from app.core.rate_limit import (
    RateLimit,
    RateLimitStoreUnavailable,
    RedisCounterStore,
    client_ip,
    enforce,
    normalized_email,
)
from app.core.rate_limit_policies import (
    CONTACT_SEARCH_PER_USER,
    ENRICH_PERSON_PER_USER,
    KEY_SAVE_PER_USER,
    LOGIN_PER_EMAIL,
    LOGIN_PER_IP,
    OUTREACH_DRAFT_PER_USER,
    RESEARCH_PER_USER,
    RESUME_PARSE_PER_USER,
)
from app.core.security import create_access_token
from app.core.settings import settings
from app.main import app

TINY = RateLimit("test:tiny", limit=2, window_seconds=600)


def _request(peer: str = "203.0.113.9", forwarded: str | None = None):
    headers = {"x-forwarded-for": forwarded} if forwarded is not None else {}
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)


def _fill(store, limit: RateLimit, identity: str) -> None:
    """Puts a key at its limit, so the next hit is the first one refused."""
    key = rate_limit._key(limit, identity)
    store.counts[key] = limit.limit
    store.ttl[key] = 125


async def test_hits_up_to_the_limit_pass_and_the_next_is_refused():
    await enforce(TINY, "a")
    await enforce(TINY, "a")

    with pytest.raises(AppError) as refused:
        await enforce(TINY, "a")

    assert refused.value.status_code == 429
    assert refused.value.code == "rate_limited"
    assert refused.value.details == {"retry_after_seconds": 600}
    assert refused.value.headers == {"Retry-After": "600"}
    assert refused.value.message == "Too many attempts. Try again in 10 minutes."


async def test_identities_and_limits_count_separately():
    other = RateLimit("test:other", limit=2, window_seconds=600)
    for _ in range(2):
        await enforce(TINY, "a")

    await enforce(TINY, "b")
    await enforce(other, "a")


async def test_keys_never_hold_the_identity_in_plain_text(rate_limit_store):
    await enforce(TINY, "someone@example.com")

    [key] = rate_limit_store.counts
    assert "someone" not in key
    assert key.startswith("inroad:rate:test:tiny:")


async def test_disabled_limits_never_count(monkeypatch, rate_limit_store):
    monkeypatch.setattr(settings, "rate_limit_enabled", False)

    for _ in range(5):
        await enforce(TINY, "a")

    assert rate_limit_store.counts == {}


async def test_an_unavailable_store_lets_the_request_through(monkeypatch):
    class DownStore:
        async def increment(self, key, window_seconds):
            raise RateLimitStoreUnavailable("redis down")

    monkeypatch.setattr(rate_limit, "store", DownStore())

    for _ in range(5):
        await enforce(TINY, "a")


def test_short_waits_read_as_a_minute():
    assert rate_limit._wait_message(30) == "Too many attempts. Try again in a minute."
    assert rate_limit._wait_message(61) == "Too many attempts. Try again in 2 minutes."


def test_emails_are_normalized_so_case_cannot_dodge_the_limit():
    assert normalized_email("  Someone@Example.COM ") == "someone@example.com"


def test_without_trusted_proxies_the_socket_address_is_used(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_hops", 0)

    assert client_ip(_request(forwarded="198.51.100.1")) == "203.0.113.9"


def test_behind_one_proxy_the_entry_it_appended_is_used(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)

    # The leftmost entry was written by the client and is ignored.
    assert client_ip(_request(forwarded="1.1.1.1, 198.51.100.7")) == "198.51.100.7"


def test_behind_two_proxies_the_second_entry_from_the_right_is_used(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_hops", 2)

    forwarded = "1.1.1.1, 198.51.100.7, 10.0.0.2"
    assert client_ip(_request(forwarded=forwarded)) == "198.51.100.7"


def test_a_short_forwarded_header_falls_back_to_the_socket(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_hops", 2)

    assert client_ip(_request(forwarded="198.51.100.7")) == "203.0.113.9"


class FakePipeline:
    def __init__(self, redis):
        self.redis = redis
        self.calls: list[tuple] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def set(self, key, value, ex, nx):
        self.calls.append(("set", key, value, ex, nx))

    def incr(self, key):
        self.calls.append(("incr", key))

    def ttl(self, key):
        self.calls.append(("ttl", key))

    async def execute(self):
        if self.redis.error:
            raise self.redis.error
        self.redis.pipelines.append(self.calls)
        return [True, 3, self.redis.ttl]


class FakeRedis:
    def __init__(self, ttl=42, error=None):
        self.ttl = ttl
        self.error = error
        self.pipelines: list[list[tuple]] = []
        self.transaction = None

    def pipeline(self, transaction):
        self.transaction = transaction
        return FakePipeline(self)


async def test_redis_store_starts_the_window_once_then_counts(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr(rate_limit, "get_arq_pool", lambda: redis)

    assert await RedisCounterStore().increment("k", 900) == (3, 42)

    assert redis.transaction is True
    assert redis.pipelines == [[("set", "k", 0, 900, True), ("incr", "k"), ("ttl", "k")]]


async def test_redis_store_uses_the_window_when_the_key_has_no_ttl(monkeypatch):
    monkeypatch.setattr(rate_limit, "get_arq_pool", lambda: FakeRedis(ttl=-1))

    assert await RedisCounterStore().increment("k", 900) == (3, 900)


async def test_redis_store_reports_a_connection_failure_as_unavailable(monkeypatch):
    redis = FakeRedis(error=RedisConnectionError("refused"))
    monkeypatch.setattr(rate_limit, "get_arq_pool", lambda: redis)

    with pytest.raises(RateLimitStoreUnavailable):
        await RedisCounterStore().increment("k", 900)


async def test_redis_store_reports_an_unstarted_pool_as_unavailable(monkeypatch):
    def not_started():
        raise RuntimeError("arq pool not started")

    monkeypatch.setattr(rate_limit, "get_arq_pool", not_started)

    with pytest.raises(RateLimitStoreUnavailable):
        await RedisCounterStore().increment("k", 900)


# --- Over HTTP. No lifespan: a refused request never reaches the database or
# Redis, and these tests only send requests that are refused.


def _auth(user_id) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


def test_login_over_its_ip_limit_returns_429_with_retry_after(rate_limit_store):
    _fill(rate_limit_store, LOGIN_PER_IP, "testclient")

    response = TestClient(app).post(
        "/api/auth/login", json={"email": "a@example.com", "password": "whatever-123"}
    )

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "125"
    assert response.json()["error"]["code"] == "rate_limited"


def test_login_over_its_email_limit_is_refused_whatever_the_case(rate_limit_store):
    _fill(rate_limit_store, LOGIN_PER_EMAIL, "target@example.com")

    response = TestClient(app).post(
        "/api/auth/login", json={"email": "Target@Example.com", "password": "whatever-123"}
    )

    assert response.status_code == 429


def test_a_signed_out_caller_gets_401_not_429_on_a_user_limited_route(rate_limit_store):
    response = TestClient(app).post("/api/companies/match")

    assert response.status_code == 401
    assert rate_limit_store.counts == {}


@pytest.mark.parametrize(
    ("method", "path", "limit"),
    [
        ("post", "/api/companies/research?domain=acme.com", RESEARCH_PER_USER),
        ("post", "/api/companies/research/stream?domain=acme.com", RESEARCH_PER_USER),
        ("post", f"/api/people/{uuid4()}/outreach/0", OUTREACH_DRAFT_PER_USER),
        ("post", "/api/resume/parse", RESUME_PARSE_PER_USER),
        ("put", "/api/connections/hunter", KEY_SAVE_PER_USER),
        ("post", f"/api/companies/{uuid4()}/contacts/search", CONTACT_SEARCH_PER_USER),
        ("post", f"/api/people/{uuid4()}/enrich", ENRICH_PERSON_PER_USER),
    ],
)
def test_paid_routes_refuse_a_user_over_their_limit(rate_limit_store, method, path, limit):
    user_id = uuid4()
    _fill(rate_limit_store, limit, str(user_id))

    response = getattr(TestClient(app), method)(path, headers=_auth(user_id))

    assert response.status_code == 429
