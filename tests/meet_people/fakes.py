"""Fakes for the meet people tests: sourcing's people search and company
people endpoints over httpx.MockTransport, a scoring model, and goals."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx

from app.goals import service as goals_service
from app.goals.schemas import GoalCreate
from app.jobs import pipeline_job
from app.pipelines.meet_people.services import people_search
from app.pipelines.meet_people.services.search_client import PeopleSearchClient
from app.services.llm_resolver import ResolvedLLM

INTENT = {
    "who": "Product managers at fintech startups",
    "why": "Learn about payments",
    "where": ["Karachi"],
}
PLAN = {
    "kinds": ["product_design_marketing"],
    "roles": ["Product Manager"],
    "role_synonyms": ["PM"],
    "topics": ["fintech"],
    "places": ["Karachi", "Pakistan"],
    "queries": ["fintech product managers"],
    "too_vague": False,
    "widen_prompts": ["Which companies?", "Any city in Pakistan?"],
}
NOW = datetime(2026, 12, 16, 9, 0, tzinfo=UTC).isoformat()


def person(name: str, org: str = "Payfast", domain: str | None = "payfast.pk", **extra) -> dict:
    return {
        "name": name,
        "title": "Product Manager",
        "org": org,
        "org_domain": domain,
        "place": "Karachi",
        "links": {"linkedin": None, "website": None, "github": None},
        "sources": [
            {
                "url": f"https://lu.ma/{name.split()[0].lower()}",
                "kind": "event",
                "quote": f"{name} is a Product Manager at {org}.",
                "seen_at": NOW,
            }
        ],
        "found_by": ["event"],
    } | extra


FIVE = [
    person("Ayesha Khan"),
    person("Bilal Ahmed", "SadaPay", "sadapay.pk"),
    person("Sara Malik", "NayaPay", "nayapay.com"),
    person("Usman Tariq", "Abhi", "abhi.com.pk"),
    person("Hina Raza", "Tag", "tag.co"),
]


def search_body(request_id: str, *, people=(), status="completed", **extra) -> dict:
    return {
        "id": str(uuid4()),
        "request_id": request_id,
        "status": status,
        "created_at": NOW,
        "plan": PLAN,
        "companies": [],
        "people": list(people),
        "removed": {"name_not_on_page": 1},
        "notes": [],
        "usage": {"olostep_credits": 98, "olostep_searches": 6, "olostep_reads": 8, "llm_calls": 2},
        "needs_detail": False,
    } | extra


def listing(domain: str, people=()) -> dict:
    # Read just now: a listing older than 14 days is read again.
    read_at = datetime.now(UTC).isoformat()
    return {
        "domain": domain,
        "coverage": [
            {
                "provider": "first_party",
                "last_attempt_at": read_at,
                "last_attempt_outcome": "succeeded",
            }
        ],
        "people": list(people),
        "company_channels": [],
    }


def team_person(name: str, title: str = "Product Manager", page: str = "https://x.io/team") -> dict:
    return {
        "id": str(uuid4()),
        "display_name": name,
        "affiliations": [
            {
                "kind": "staff",
                "roles": [
                    {
                        "title": title,
                        "evidence": [
                            {"page_url": page, "excerpt": f"{name} - {title}", "observed_at": NOW}
                        ],
                    }
                ],
            }
        ],
        "channels": [],
    }


class FakeSourcing:
    """Answers /v1/people-searches by round (idempotent per request_id) and
    /v1/company-people from a dict of listings. Records what was sent."""

    def __init__(
        self,
        rounds: dict[int, dict] | None = None,
        listings: dict[str, dict] | None = None,
        fail_gets: int = 0,
    ) -> None:
        self.rounds = rounds or {0: {"people": FIVE}}
        self.listings = listings or {}
        self.fail_gets = fail_gets
        self.sent: list[dict] = []
        self.searches: dict[str, dict] = {}
        self.read_domains: list[str] = []
        # The search ids sourcing was asked to stop.
        self.cancelled: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/people-searches" and request.method == "POST":
            body = json.loads(request.content)
            self.sent.append(body)
            rid = body["request_id"]
            if rid not in self.searches:
                answer = self.rounds.get(body["round"], {"people": []})
                self.searches[rid] = search_body(rid, **answer)
            return httpx.Response(202, json=self.searches[rid])
        if path.startswith("/v1/people-searches/") and path.endswith("/cancel"):
            search_id = path.split("/")[-2]
            self.cancelled.append(search_id)
            found = next(s for s in self.searches.values() if s["id"] == search_id)
            found["status"] = "completed"
            return httpx.Response(202, json=found)
        if path.startswith("/v1/people-searches/"):
            if self.fail_gets:
                self.fail_gets -= 1
                return httpx.Response(503, json={"error": {"code": "unavailable"}})
            search_id = path.rsplit("/", 1)[-1]
            found = next(s for s in self.searches.values() if s["id"] == search_id)
            return httpx.Response(200, json=found)
        if path == "/v1/company-people":
            domain = parse_qs(urlsplit(str(request.url)).query)["domain"][0]
            self.read_domains.append(domain)
            return httpx.Response(200, json=self.listings.get(domain, listing(domain)))
        return httpx.Response(404, json={"error": {"code": "not_found"}})


def use_sourcing(monkeypatch, fake: FakeSourcing) -> None:
    async def no_sleep(seconds: float) -> None:
        return None

    async def token(*, audience: str, scope: str) -> str:
        return "token"

    def open_client() -> PeopleSearchClient:
        return PeopleSearchClient(
            "http://sourcing.internal:8001/",
            token,
            http=httpx.AsyncClient(transport=httpx.MockTransport(fake)),
            sleep=no_sleep,
            max_attempts=1,
        )

    monkeypatch.setattr(people_search, "open_client", open_client)


class FakeModel:
    """Answers every check "match", with evidence from the person's line,
    unless told otherwise per name: {"Hina Raza": {"role": "no"}}. Or fails."""

    def __init__(
        self,
        checks: dict[str, dict[str, str]] | None = None,
        error: Exception | None = None,
        options: list[dict] | None = None,
    ) -> None:
        self.checks = checks or {}
        self.error = error
        self.options = options or []
        self.prompts: list[str] = []

    async def generate_structured(self, prompt: str, schema):
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        if schema.__name__ == "Suggestions":
            return schema.model_validate({"options": self.options})
        people = []
        for line in prompt.splitlines():
            head, _, rest = line.partition(". ")
            if head.isdigit() and " | " in rest:
                name, title, _org, place, quote = rest.split(" | ", 4)
                wanted = self.checks.get(name, {})
                evidence = {"role": title, "field": quote, "place": place, "subject": quote}
                people.append(
                    {
                        "n": int(head),
                        **{
                            c: {"result": wanted.get(c, "match"), "evidence": evidence[c]}
                            for c in ("role", "field", "place", "subject")
                        },
                        "why": quote,
                    }
                )
        return schema.model_validate({"people": people})

    async def aclose(self) -> None:
        return None


def use_model(monkeypatch, model: FakeModel) -> None:
    from app.services import llm_resolver

    async def resolve(db, *, user_id, purpose):
        assert purpose == "outreach_draft"
        return ResolvedLLM(provider=model, owns_client=False)

    monkeypatch.setattr(llm_resolver, "resolve_provider", resolve)


def use_sessions(monkeypatch, db_session) -> None:
    @asynccontextmanager
    async def factory():
        yield db_session

    monkeypatch.setattr(pipeline_job, "async_session_factory", factory)


async def meet_goal(db_session, user_id, intent: dict | None = None):
    return await goals_service.create_goal(
        db_session,
        user_id=user_id,
        body=GoalCreate(journey="meet_people", title="Meet fintech PMs", intent=intent or INTENT),
    )
