"""A scripted inroad-intelligence for the sync tests: answers its routes the
way the real service does and records what it was sent."""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx

from app.services.intelligence_client import IntelligenceClient

BASE = "http://intelligence.test"
SCOPES = {
    "/v1/profiles": "profiles:write",
    "/v1/matches": "matches:read",
    "/v1/feedback": "feedback:write",
    "/v1/ratings": "ratings:write",
    "/v1/preferences": "preferences:read",
}


class FakeIntelligence:
    """Answers like inroad-intelligence and records what it was sent."""

    def __init__(self) -> None:
        self.profiles: dict[str, dict[str, Any]] = {}
        self.matches: list[dict[str, Any]] = []
        self.feedback: list[tuple[str, str]] = []
        self.ratings: dict[str, list[dict[str, Any]]] = {}
        # What GET /v1/preferences answers, for every user.
        self.learned: dict[str, Any] = {}
        self.requests: list[str] = []
        self.reject: set[str] = set()
        self.missing: set[str] = set()
        self.down = False
        self.signed = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(f"{request.method} {path}")
        token = request.headers["authorization"]
        if self.signed:
            assert token.startswith("Bearer ey")
        else:
            (scope,) = (s for prefix, s in SCOPES.items() if path.startswith(prefix))
            assert token == f"Bearer token-for-{scope}"
        if self.down:
            return httpx.Response(503, json={"error": {"code": "unavailable"}})
        if path.startswith("/v1/profiles/"):
            user_id = path.rsplit("/", 1)[1]
            if request.method == "DELETE":
                self.profiles.pop(user_id, None)
            elif user_id in self.reject:
                return httpx.Response(422, json={"error": {"code": "validation_error"}})
            else:
                self.profiles[user_id] = json.loads(request.content)
            return httpx.Response(204)
        if path.startswith("/v1/ratings/"):
            user_id = path.rsplit("/", 1)[1]
            if user_id in self.reject:
                return httpx.Response(422, json={"error": {"code": "validation_error"}})
            self.ratings[user_id] = json.loads(request.content)["ratings"]
            return httpx.Response(204)
        if path.startswith("/v1/preferences/"):
            user_id = path.rsplit("/", 1)[1]
            count = len(self.ratings.get(user_id, []))
            return httpx.Response(200, json={**self.learned, "ratings": count})
        if path == "/v1/matches":
            cursor = request.url.params.get("cursor")
            start = int(cursor) if cursor else 0
            items = self.matches[start : start + int(request.url.params["limit"])]
            next_cursor = str(start + len(items)) if items else cursor
            return httpx.Response(200, json={"items": items, "next_cursor": next_cursor})
        body = json.loads(request.content)
        if body["match_id"] in self.missing:
            return httpx.Response(404, json={"error": {"code": "match_not_found"}})
        self.feedback.append((body["match_id"], body["action"]))
        return httpx.Response(204)

    def client(self) -> IntelligenceClient:
        async def tokens(*, audience: str, scope: str) -> str:
            assert audience == "inroad-intelligence"
            return f"token-for-{scope}"

        return IntelligenceClient(
            BASE, tokens, http=httpx.AsyncClient(transport=httpx.MockTransport(self))
        )

    def add_match(self, user_id: uuid.UUID, **overrides: Any) -> str:
        match = {
            "match_id": str(uuid.uuid4()),
            "user_id": str(user_id),
            "signal_id": str(uuid.uuid4()),
            "domain": "acme.com",
            "kind": "hiring_fit",
            "signal_type": "hiring_announcement",
            "provider": "hn_hiring",
            "title": "Acme | Backend Engineer | Remote",
            "url": "https://news.ycombinator.com/item?id=1",
            "excerpt": "Acme | Backend Engineer | Remote",
            "event_start": "2026-10-01",
            "score": 0.82,
            "reasons": ["You target Backend Engineer", "Remote"],
            "created_at": datetime.now(UTC).isoformat(),
            **overrides,
        }
        self.matches.append(match)
        return str(match["match_id"])


def same_session(db):  # type: ignore[no-untyped-def]
    """The sync opens sessions itself; in a test they are the test's own
    session, whose commits are savepoints rolled back at the end."""

    @asynccontextmanager
    async def sessions():  # type: ignore[no-untyped-def]
        yield db

    return sessions
