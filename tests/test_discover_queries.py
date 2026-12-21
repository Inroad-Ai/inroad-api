"""Discover query cards: sourcing's catalog and intelligence's ranked results
behind httpx.MockTransport. Both upstreams are scripted; every company is
synthetic. Sync router tests drive the real app, like test_cache_history."""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.errors import AppError
from app.core.security import create_access_token
from app.schemas.intelligence import IntelligenceProfile
from app.services import discover_queries as svc
from app.services import intelligence_client as ic
from app.services import sourcing_client as sc

CATALOG: list[dict[str, Any]] = [
    {
        "slug": "ai-amsterdam",
        "label": "AI companies in Amsterdam",
        "category": "industry_location",
        "filters": {"industry": "ai", "country": "NL", "city": "Amsterdam"},
    },
    {
        "slug": "recently-funded",
        "label": "Recently funded startups",
        "category": "signal",
        "filters": {"signal": "funding_recent", "days": 90},
    },
    {
        "slug": "backend-eu",
        "label": "Backend engineering in EU",
        "category": "role",
        "filters": {"role_keyword": ["backend", "java", "kotlin"], "region": "EU"},
    },
]

# Per-user stories: what a Java, a TypeScript and a profile-less user see.
JAVA, TYPESCRIPT, NO_PROFILE = uuid4(), uuid4(), uuid4()
JAVA_PROFILE = IntelligenceProfile(
    target_roles=["Backend Engineer"],
    skills=["Java", "Spring"],
    location="Berlin",
    work_preference=["remote"],
    followed_domains=[],
    years_experience=6,
    excluded_countries=["RU"],
)


def item(domain: str, score: float, reasons: list[str], **fields: Any) -> dict[str, Any]:
    return {
        "domain": domain,
        "signal_id": str(uuid4()),
        "signal_type": "hiring",
        "title": f"{domain} | Engineer",
        "url": f"https://jobs.example.com/{domain}",
        "excerpt": None,
        "event_start": None,
        "observed_at": "2026-11-20T10:00:00+00:00",
        "score": score,
        "reasons": reasons,
        "signal_count": 1,
        **fields,
    }


RESULTS: dict[UUID, dict[str, Any]] = {
    JAVA: {
        "personalized": True,
        "applied_filters": CATALOG[2]["filters"],
        "ignored_filters": [],
        "matched": 2,
        "truncated": False,
        "items": [
            item("javashop.example", 0.91, ["You target Java Developer", "Java skill"]),
            item("kotlinco.example", 0.64, ["Kotlin is close to Java"]),
        ],
    },
    TYPESCRIPT: {
        "personalized": True,
        "applied_filters": CATALOG[2]["filters"],
        "ignored_filters": ["region"],
        "matched": 1,
        "truncated": True,
        "items": [item("tsstudio.example", 0.77, ["TypeScript skill"])],
    },
    NO_PROFILE: {
        "personalized": False,
        "applied_filters": CATALOG[2]["filters"],
        "ignored_filters": [],
        "matched": 0,
        "truncated": False,
        "items": [],
    },
}


class Upstreams:
    """Scripted sourcing and intelligence, recording what each was sent."""

    def __init__(self) -> None:
        self.sourcing_seen: list[tuple[str, str, str]] = []
        self.intel_bodies: list[dict[str, Any]] = []
        self.intel_scopes: list[str] = []
        self.sourcing_down = False
        self.index_down = False
        self.jobs: list[dict[str, Any]] = []
        self.index_bodies: list[dict[str, Any]] = []
        self.intel_down = False

    def sourcing(self, request: httpx.Request) -> httpx.Response:
        scope = request.headers["authorization"].removeprefix("Bearer ")
        self.sourcing_seen.append((request.method, request.url.raw_path.decode(), scope))
        path = request.url.path
        if path == "/v1/opportunities/search":
            self.index_bodies.append(json.loads(request.content))
            if self.index_down:
                return httpx.Response(503, json={"error": {"code": "unavailable"}})
            return httpx.Response(200, json={"items": self.jobs})
        if self.sourcing_down:
            return httpx.Response(503, json={"error": {"code": "unavailable"}})
        if path == "/v1/domain-queries":
            category = request.url.params.get("category")
            cards = [c for c in CATALOG if category in (None, c["category"])]
            return httpx.Response(200, json=cards)
        slug = path.rsplit("/", 1)[1]
        card = next((c for c in CATALOG if c["slug"] == slug), None)
        if card is None:
            return httpx.Response(404, json={"error": {"code": "not_found"}})
        return httpx.Response(200, json={**card, "extra_field": "ignored"})

    def intelligence(self, request: httpx.Request) -> httpx.Response:
        self.intel_scopes.append(request.headers["authorization"].removeprefix("Bearer "))
        if self.intel_down:
            return httpx.Response(503, json={"error": {"code": "unavailable"}})
        body = json.loads(request.content)
        self.intel_bodies.append(body)
        return httpx.Response(200, json=RESULTS[UUID(body["user_id"])])

    def sourcing_factory(self) -> Callable[[], sc.SourcingClient]:
        async def tokens(*, audience: str, scope: str) -> str:
            return scope

        async def no_sleep(_: float) -> None:
            return None

        return lambda: sc.SourcingClient(
            "http://sourcing.test",
            tokens,
            http=httpx.AsyncClient(transport=httpx.MockTransport(self.sourcing)),
            sleep=no_sleep,
            max_attempts=1,
        )

    def intelligence_factory(self) -> Callable[[], ic.IntelligenceClient]:
        async def tokens(*, audience: str, scope: str) -> str:
            return scope

        return lambda: ic.IntelligenceClient(
            "http://intelligence.test",
            tokens,
            http=httpx.AsyncClient(transport=httpx.MockTransport(self.intelligence)),
        )


@pytest.fixture(autouse=True)
def _fresh_results_cache():
    svc._local.clear()
    yield
    svc._local.clear()


@pytest.fixture
def upstreams() -> Upstreams:
    return Upstreams()


async def test_the_catalog_is_listed_with_the_signals_read_scope(upstreams):
    cards = await svc.list_queries(sourcing_factory=upstreams.sourcing_factory())
    assert [c.slug for c in cards] == ["ai-amsterdam", "recently-funded", "backend-eu"]
    assert cards[2].filters["role_keyword"] == ["backend", "java", "kotlin"]
    assert upstreams.sourcing_seen == [("GET", "/v1/domain-queries", "signals:read")]


async def test_the_category_is_passed_to_sourcing(upstreams):
    cards = await svc.list_queries("signal", sourcing_factory=upstreams.sourcing_factory())
    assert [c.slug for c in cards] == ["recently-funded"]
    assert upstreams.sourcing_seen[0][1] == "/v1/domain-queries?category=signal"


@pytest.mark.parametrize("user", [JAVA, TYPESCRIPT, NO_PROFILE])
async def test_a_card_runs_for_each_user_with_the_cards_own_filters(upstreams, user):
    out = await svc.run_query(
        user,
        "backend-eu",
        sourcing_factory=upstreams.sourcing_factory(),
        intelligence_factory=upstreams.intelligence_factory(),
    )
    assert upstreams.intel_bodies == [
        {"user_id": str(user), "filters": CATALOG[2]["filters"], "limit": 40}
    ]
    assert upstreams.intel_scopes == ["queries:read"]
    assert out.personalized is (user != NO_PROFILE)
    assert out.matched == RESULTS[user]["matched"]
    assert [i.domain for i in out.items] == [i["domain"] for i in RESULTS[user]["items"]]


async def test_results_keep_scores_reasons_and_flags(upstreams):
    out = await svc.run_query(
        TYPESCRIPT,
        "backend-eu",
        5,
        sourcing_factory=upstreams.sourcing_factory(),
        intelligence_factory=upstreams.intelligence_factory(),
    )
    assert upstreams.intel_bodies[0]["limit"] == 10
    assert out.truncated is True
    assert out.ignored_filters == ["region"]
    assert out.items[0].score == 0.77
    assert out.items[0].reasons == ["TypeScript skill"]


async def test_an_unknown_slug_is_a_404_and_intelligence_is_not_called(upstreams):
    with pytest.raises(AppError) as err:
        await svc.run_query(
            JAVA,
            "nope",
            sourcing_factory=upstreams.sourcing_factory(),
            intelligence_factory=upstreams.intelligence_factory(),
        )
    assert (err.value.status_code, err.value.code) == (404, "query_not_found")
    assert upstreams.intel_bodies == []


async def test_sourcing_down_is_a_503_without_leaking_details(upstreams):
    upstreams.sourcing_down = True
    with pytest.raises(AppError) as err:
        await svc.list_queries(sourcing_factory=upstreams.sourcing_factory())
    assert (err.value.status_code, err.value.code) == (503, "discover_unavailable")
    assert "unavailable" not in err.value.message.lower().replace("unavailable right now", "")


async def test_both_sources_down_is_a_503(upstreams):
    upstreams.intel_down = True
    upstreams.index_down = True
    with pytest.raises(AppError) as err:
        await svc.run_query(
            JAVA,
            "backend-eu",
            sourcing_factory=upstreams.sourcing_factory(),
            intelligence_factory=upstreams.intelligence_factory(),
        )
    assert err.value.status_code == 503


async def test_unconfigured_upstreams_are_a_503():
    def not_configured() -> sc.SourcingClient:
        raise sc.SourcingNotConfigured("INROAD_SOURCING_BASE_URL is not set")

    with pytest.raises(AppError) as err:
        await svc.list_queries(sourcing_factory=not_configured)
    assert err.value.status_code == 503


def auth(user_id: UUID) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


@pytest.fixture
def client(monkeypatch, upstreams):
    """The real app, with the service's clients pointed at the scripted upstreams."""
    from app.main import app

    monkeypatch.setattr(
        svc,
        "list_queries",
        functools.partial(svc.list_queries, sourcing_factory=upstreams.sourcing_factory()),
    )
    monkeypatch.setattr(
        svc,
        "run_query",
        functools.partial(
            svc.run_query,
            sourcing_factory=upstreams.sourcing_factory(),
            intelligence_factory=upstreams.intelligence_factory(),
        ),
    )

    async def profile_for(db, user_id):
        return JAVA_PROFILE if user_id == JAVA else None

    monkeypatch.setattr(svc, "profile_for", profile_for)
    with TestClient(app) as test_client:
        yield test_client


def test_the_routes_need_a_signed_in_user(client):
    assert client.get("/api/discover/queries").status_code == 401
    assert client.post("/api/discover/query-results", json={"slug": "x"}).status_code == 401


def test_the_live_search_and_save_routes_need_a_signed_in_user(client):
    assert (
        client.post("/api/discover/query-results/live-search", json={"slug": "x"}).status_code
        == 401
    )
    assert client.get(f"/api/discover/query-results/live-search/{uuid4()}").status_code == 401
    body = {"items": [{"domain": "a.example"}]}
    assert client.post("/api/discover/query-results/save", json=body).status_code == 401


def test_get_queries_returns_the_cards(client):
    response = client.get("/api/discover/queries?category=role", headers=auth(JAVA))
    assert response.status_code == 200
    assert [c["slug"] for c in response.json()] == ["backend-eu"]
    assert set(response.json()[0]) == {"slug", "label", "category", "filters"}


def test_post_query_results_ranks_for_the_caller_only(client, upstreams):
    response = client.post(
        "/api/discover/query-results", json={"slug": "backend-eu"}, headers=auth(JAVA)
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "personalized",
        "applied_filters",
        "ignored_filters",
        "matched",
        "truncated",
        "items",
        "available_filters",
        "cached",
        "cached_at",
    }
    assert [i["domain"] for i in body["items"]] == ["javashop.example", "kotlinco.example"]
    assert upstreams.intel_bodies[0]["user_id"] == str(JAVA)
    assert upstreams.intel_bodies[0]["profile"] == JAVA_PROFILE.model_dump()


def test_post_sends_no_profile_for_a_user_without_one(client, upstreams):
    response = client.post(
        "/api/discover/query-results", json={"slug": "backend-eu"}, headers=auth(NO_PROFILE)
    )
    assert response.status_code == 200
    assert "profile" not in upstreams.intel_bodies[0]


async def test_the_profile_is_sent_to_intelligence_when_given(upstreams):
    await svc.run_query(
        JAVA,
        "backend-eu",
        profile=JAVA_PROFILE,
        sourcing_factory=upstreams.sourcing_factory(),
        intelligence_factory=upstreams.intelligence_factory(),
    )
    assert upstreams.intel_bodies[0]["profile"]["skills"] == ["Java", "Spring"]
    assert set(upstreams.intel_bodies[0]["profile"]) == set(JAVA_PROFILE.model_dump())


async def test_a_profile_is_sent_whether_or_not_alerts_are_on(db_session):
    from app.services import settings as settings_service
    from tests.goal_helpers import goal_id_for
    from tests.helpers import make_user

    user_id = await make_user(db_session, "disc@profile.test")
    assert await svc.profile_for(db_session, user_id) is None  # no goal yet
    await goal_id_for(db_session, user_id)
    profile = await svc.profile_for(db_session, user_id)
    assert profile is not None and profile.target_roles == []

    await settings_service.update_settings(
        db_session, user_id=user_id, opportunity_alerts_enabled=True
    )
    assert await svc.profile_for(db_session, user_id) is not None

    await settings_service.update_settings(
        db_session, user_id=user_id, opportunity_alerts_enabled=False
    )
    assert await svc.profile_for(db_session, user_id) is not None


def test_post_rejects_a_bad_slug_and_limit(client):
    for body in (
        {"slug": "Bad Slug"},
        {"slug": "backend-eu", "limit": 0},
        {"slug": "backend-eu", "limit": 51},
        {"slug": "backend-eu", "user_id": str(JAVA)},
    ):
        response = client.post("/api/discover/query-results", json=body, headers=auth(JAVA))
        assert response.status_code == 422, body


def test_post_unknown_slug_is_404(client):
    response = client.post("/api/discover/query-results", json={"slug": "nope"}, headers=auth(JAVA))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "query_not_found"
