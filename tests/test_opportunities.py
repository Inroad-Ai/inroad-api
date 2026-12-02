"""The Opportunities page: intelligence's ranked ATS postings behind
httpx.MockTransport. The upstream is scripted and every company is
synthetic."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from app.core.errors import AppError
from app.services import intelligence_client as ic
from app.services import opportunities as svc

USER = uuid4()


def ranked(domain: str, matched: list[str], missing: list[str]) -> dict[str, Any]:
    return {
        "job_id": str(uuid4()),
        "domain": domain,
        "provider": "greenhouse",
        "title": f"Senior Backend Engineer at {domain}",
        "url": f"https://boards.greenhouse.io/{domain}/1",
        "locations": ["Remote, Pakistan"],
        "country": "PK",
        "workplace_type": "remote",
        "employment_type": None,
        "posted_at": None,
        "first_seen_at": "2026-12-01T10:00:00+00:00",
        "score": 0.62,
        "relevance": {"matched": matched, "missing": missing, "stated": bool(matched or missing)},
        "place": "Remote, open to Pakistan",
        "extra_field": "ignored",
    }


RESULT: dict[str, Any] = {
    "items": [
        ranked("acme.example", ["Python", "Django"], ["Kubernetes"]),
        ranked("beta.example", [], []),
    ],
    "near_misses": [
        {
            "job_id": str(uuid4()),
            "domain": "gamma.example",
            "title": "Staff Backend Engineer",
            "url": "https://boards.greenhouse.io/gamma/9",
            "reason": "Remote, but only within United States",
        }
    ],
    "considered": 2000,
    "passed_gates": 166,
}


class Intelligence:
    """Scripted intelligence, recording what it was sent."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.scopes: list[str] = []
        self.paths: list[str] = []
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.scopes.append(request.headers["authorization"].removeprefix("Bearer "))
        self.paths.append(request.url.path)
        if self.down:
            return httpx.Response(503, json={"error": {"code": "unavailable"}})
        self.bodies.append(json.loads(request.content))
        return httpx.Response(200, json=RESULT)

    def factory(self) -> Callable[[], ic.IntelligenceClient]:
        async def tokens(*, audience: str, scope: str) -> str:
            return scope

        return lambda: ic.IntelligenceClient(
            "http://intelligence.test",
            tokens,
            http=httpx.AsyncClient(transport=httpx.MockTransport(self)),
        )


@pytest.fixture
def intelligence() -> Intelligence:
    return Intelligence()


async def test_the_page_is_served_with_the_matches_read_scope(db_session, intelligence):
    await svc.list_opportunities(
        db_session, user_id=USER, limit=25, intelligence_factory=intelligence.factory()
    )

    assert intelligence.paths == ["/v1/opportunities"]
    assert intelligence.scopes == ["matches:read"]


async def test_the_profile_travels_with_the_request(db_session, intelligence):
    await svc.list_opportunities(
        db_session, user_id=USER, limit=25, intelligence_factory=intelligence.factory()
    )

    sent = intelligence.bodies[0]
    assert sent["user_id"] == str(USER)
    assert sent["limit"] == 25
    # Alerts consent gates the sync, not ranking: a user who never opted
    # in still gets their profile sent.
    assert "profile" in sent
    assert set(sent["profile"]) >= {"target_roles", "skills", "location", "work_preference"}


async def test_the_breakdown_and_near_misses_come_through(db_session, intelligence):
    page = await svc.list_opportunities(
        db_session, user_id=USER, limit=25, intelligence_factory=intelligence.factory()
    )

    assert [item.domain for item in page.items] == ["acme.example", "beta.example"]
    assert page.items[0].relevance.matched == ["Python", "Django"]
    assert page.items[0].relevance.missing == ["Kubernetes"]
    assert page.items[0].relevance.stated is True
    assert page.items[1].relevance.stated is False
    assert page.near_misses[0].reason == "Remote, but only within United States"
    assert (page.considered, page.passed_gates) == (2000, 166)


async def test_an_unreachable_intelligence_is_a_503(db_session, intelligence):
    intelligence.down = True

    with pytest.raises(AppError) as caught:
        await svc.list_opportunities(
            db_session, user_id=USER, limit=25, intelligence_factory=intelligence.factory()
        )

    assert caught.value.code == "opportunities_unavailable"
    assert caught.value.status_code == 503


async def test_a_field_this_service_does_not_know_is_ignored(db_session, intelligence):
    page = await svc.list_opportunities(
        db_session, user_id=USER, limit=25, intelligence_factory=intelligence.factory()
    )

    assert not hasattr(page.items[0], "extra_field")
    assert UUID(str(page.items[0].job_id))
