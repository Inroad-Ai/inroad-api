"""services/sourcing_research.py and the research routes on the sourcing
backend: submission, polling, retry of a retryable failure, the mapping onto
CompanyDossier (facts keep their evidence; nothing is invented), and the
SSE events the frontend's strict parser accepts. SourcingClient runs against
httpx.MockTransport, never the network."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.core.settings import settings
from app.routers import companies
from app.schemas.dossier import CompanyDossier, CompanyProfile, ResearchCoverage
from app.schemas.sourcing import SourcingSignalList
from app.services import sourcing_client as sc
from app.services import sourcing_research as sr

pytestmark = pytest.mark.asyncio

RUN_ID = uuid4()
NOW = datetime(2026, 10, 23, 14, 5, tzinfo=UTC)
REQUEST_ID = "company-research:stripe.com:2026102314"
HOME_ID, ABOUT_ID, CAREERS_ID = uuid4(), uuid4(), uuid4()

# What the frontend's parser accepts (inroad-web lib/api-client/client.ts).
STEPS = {"site", "jobs", "facts", "news", "people"}
PHASES = {"verified", "gathering", "creating_brief", "saving"}
SOURCES = {"homepage", "news", "hiring", "people"}


def run_body(status: str, error: str | None = None) -> dict:
    body = {
        "id": str(RUN_ID),
        "request_id": REQUEST_ID,
        "domain": "stripe.com",
        "status": status,
        "created_at": "2026-10-23T14:05:00Z",
    }
    if error:
        body["error"] = {"code": error, "message": "generic"}
    return body


def results_body(*, facts: list[dict] | None = None, documents: list[dict] | None = None) -> dict:
    return {
        "run_id": str(RUN_ID),
        "domain": "stripe.com",
        "status": "completed",
        "completed_at": "2026-10-23T14:06:00Z",
        "documents": documents
        if documents is not None
        else [
            _doc(HOME_ID, "https://stripe.com", "home", "Stripe | Financial Infrastructure"),
            _doc(ABOUT_ID, "https://stripe.com/about", "about", "About Us | Stripe"),
            _doc(CAREERS_ID, "https://stripe.com/careers", "careers", "Stripe Careers"),
        ],
        "facts": facts
        if facts is not None
        else [
            _fact("company_description", {"text": "Stripe is a technology company."}, ABOUT_ID),
            _fact("business_model", {"text": "Programmable financial infrastructure."}, ABOUT_ID),
            _fact("hiring_status", {"text": "The company is actively hiring."}, CAREERS_ID),
            _fact("product", {"name": "Billing", "description": "Recurring billing."}, HOME_ID),
        ],
    }


def _doc(doc_id, url, page_type, title, acquired_via=None):
    body = {
        "id": str(doc_id),
        "url": url,
        "page_type": page_type,
        "title": title,
        "fetched_at": "2026-10-23T14:05:30Z",
    }
    if acquired_via:
        body["acquired_via"] = acquired_via
    return body


def _fact(fact_type, value, doc_id):
    url = {HOME_ID: "https://stripe.com", ABOUT_ID: "https://stripe.com/about"}.get(
        doc_id, "https://stripe.com/careers"
    )
    return {
        "id": str(uuid4()),
        "fact_type": fact_type,
        "identity_key": fact_type,
        "value": value,
        "extractor": "company_profile",
        "provider": "gemini",
        "model": "gemini-3.5-flash-lite",
        "evidence": [
            {
                "source_document_id": str(doc_id),
                "source_url": url,
                "excerpt": next(iter(value.values())),
                "start_offset": 0,
                "end_offset": 10,
            }
        ],
    }


_CATEGORY = {
    "company_description": "overview",
    "business_model": "overview",
    "mission": "overview",
    "company_name": "overview",
    "industry": "overview",
    "technology": "engineering",
    "engineering_practice": "engineering",
    "hiring_status": "hiring",
    "hiring_area": "hiring",
}


def as_dossier(results: dict) -> dict:
    """The scripted v1 results as sourcing's v2 dossier (what the API now
    reads), grouped the way sourcing groups them."""
    groups: dict[str, list] = {"overview": [], "engineering": [], "hiring": []}
    products, leaders = [], []
    for fact in results["facts"]:
        evidence = [
            {"source_url": e["source_url"], "excerpt": e["excerpt"]} for e in fact["evidence"]
        ]
        if fact["fact_type"] == "product":
            products.append({**fact["value"], "evidence": evidence})
        elif fact["fact_type"] == "leader":
            leaders.append({**fact["value"], "evidence": evidence})
        elif fact["fact_type"] in _CATEGORY:
            groups[_CATEGORY[fact["fact_type"]]].append({**fact, "evidence": evidence})
    docs = results["documents"]
    return {
        "schema_version": 2,
        "run_id": results["run_id"],
        "domain": results["domain"],
        "status": "completed",
        "requested_at": "2026-10-23T14:05:00Z",
        "researched_at": results.get("completed_at"),
        "overview": groups["overview"],
        "products": products,
        "leadership": leaders,
        "engineering": groups["engineering"],
        "hiring": {
            "statements": groups["hiring"],
            "careers_pages": [d["url"] for d in docs if d["page_type"] in ("careers", "jobs")],
        },
        "documents": docs,
        "coverage": {},
    }


SIGNALS_RUN_ID, PEOPLE_RUN_ID = uuid4(), uuid4()


def collection_run(run_id, status="completed", error=None) -> dict:
    body = {
        "id": str(run_id),
        "request_id": REQUEST_ID,
        "domain": "stripe.com",
        "status": status,
        "collection_status": "ok" if status == "completed" else None,
        "attempt": 1,
    }
    if error:
        body["error"] = {"code": error, "message": "generic"}
    return body


class Sourcing:
    """A scripted sourcing API. Research replies come in order; the signals
    and people endpoints answer from their own scripts, by default a
    completed run that found nothing."""

    def __init__(
        self,
        *replies: httpx.Response,
        signals: list[httpx.Response] | None = None,
        people: list[httpx.Response] | None = None,
    ) -> None:
        self.replies = list(replies)
        self.signals = signals or [
            httpx.Response(202, json=collection_run(SIGNALS_RUN_ID)),
            httpx.Response(200, json={"domain": "stripe.com", "signals": []}),
        ]
        self.people = people or [
            httpx.Response(202, json=collection_run(PEOPLE_RUN_ID)),
            httpx.Response(200, json={"domain": "stripe.com", "people": []}),
        ]
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.startswith("/v1/company-signals"):
            return self.signals.pop(0)
        if request.url.path.startswith("/v1/company-people"):
            return self.people.pop(0)
        reply = self.replies.pop(0)
        if request.url.path.endswith("/dossier") and reply.status_code == 200:
            return httpx.Response(200, json=as_dossier(reply.json()))
        return reply

    def client(self) -> sc.SourcingClient:
        async def tokens(*, audience: str, scope: str) -> str:
            return f"token-for-{scope}"

        async def no_sleep(_seconds: float) -> None:
            return None

        return sc.SourcingClient(
            "http://127.0.0.1:8001",
            tokens,
            http=httpx.AsyncClient(transport=httpx.MockTransport(self)),
            sleep=no_sleep,
        )

    def paths(self) -> list[str]:
        """Research requests only."""
        return [
            f"{r.method} {r.url.path}"
            for r in self.requests
            if r.url.path.startswith("/v1/company-research")
        ]

    def collection_paths(self) -> list[str]:
        return [
            f"{r.method} {r.url.path}"
            for r in self.requests
            if not r.url.path.startswith("/v1/company-research")
        ]


async def research(sourcing: Sourcing, events: list | None = None) -> CompanyDossier:
    return await sr.run_sourcing_research(
        "stripe.com",
        client=sourcing.client(),
        on_progress=(events.append if events is not None else None),
        poll_interval=0.01,
        now=NOW,
    )


# --- the flow ---------------------------------------------------------


async def test_submit_poll_fetch_results_and_map():
    sourcing = Sourcing(
        httpx.Response(202, json=run_body("pending")),
        httpx.Response(200, json=run_body("running")),
        httpx.Response(
            200, json={**run_body("completed"), "started_at": "2026-10-23T14:05:02.500Z"}
        ),
        httpx.Response(200, json=results_body()),
    )
    events: list = []

    dossier = await research(sourcing, events)

    assert sourcing.paths() == [
        "POST /v1/company-research",
        f"GET /v1/company-research/{RUN_ID}",
        f"GET /v1/company-research/{RUN_ID}",
        f"GET /v1/company-research/{RUN_ID}/dossier",
    ]
    assert json.loads(sourcing.requests[0].content) == {
        "domain": "stripe.com",
        "request_id": REQUEST_ID,
        # Fresh shared research (24 h, sourcing's hiring freshness) is reused.
        "max_age_seconds": 86400,
    }
    assert sourcing.requests[0].headers["Authorization"] == "Bearer token-for-research:collect"
    assert sourcing.requests[1].headers["Authorization"] == "Bearer token-for-research:read"
    assert (dossier.research_backend, dossier.sourcing_run_id) == ("sourcing", str(RUN_ID))
    steps = [e for e in events if e["type"] == "step"]
    events = [e for e in events if e["type"] != "step"]
    assert {(e["step"], e["status"]) for e in steps} >= {
        ("site", "done"),
        ("jobs", "done"),
        ("facts", "done"),
        ("news", "done"),
        ("people", "done"),
    }
    assert events == [
        {"type": "phase", "phase": "gathering"},
        {"type": "source", "source": "homepage", "status": "done"},
        {"type": "source", "source": "hiring", "status": "done"},
        {"type": "source", "source": "news", "status": "done"},
        # No team page found: not done, and the report says why.
        {"type": "source", "source": "people", "status": "not_collected"},
        {"type": "phase", "phase": "creating_brief"},
    ]
    assert sorted(sourcing.collection_paths()) == [
        "GET /v1/company-people",
        "GET /v1/company-signals",
        "POST /v1/company-people/runs",
        "POST /v1/company-signals",
    ]
    scopes = {r.url.path: r.headers["Authorization"] for r in sourcing.requests}
    assert scopes["/v1/company-signals"].endswith(("signals:collect", "signals:read"))
    assert set(dossier.stage_ms) == {"research", "research_queue", "signals", "people"}
    assert dossier.stage_ms["research_queue"] == 2500


async def test_the_mapping_keeps_evidence_and_invents_nothing():
    sourcing = Sourcing(
        httpx.Response(202, json=run_body("completed")),
        httpx.Response(200, json=results_body()),
    )

    dossier = await research(sourcing)

    assert dossier.homepage.final_url == "https://stripe.com"
    assert dossier.homepage.title == "Stripe | Financial Infrastructure"
    assert dossier.profile.what_it_does == "Stripe is a technology company."
    assert dossier.profile.problem_solved == "Programmable financial infrastructure."
    # Sourcing states none of these, so they stay empty.
    assert dossier.profile.funding is None
    assert dossier.profile.company_size is None
    assert dossier.profile.why_reach_out_now is None
    # Signals and people ran and found nothing: an empty news list, no people.
    assert dossier.news.items == [] and dossier.people.people == []
    assert dossier.hiring.is_hiring is True
    assert dossier.hiring.open_roles is None  # not counted, not zero
    assert dossier.hiring.careers_url == "https://stripe.com/careers"
    assert dossier.errors == {}
    assert set(dossier.not_collected) == {"people"}  # no team page listed anyone
    assert dossier.partial is False  # nothing failed; news is simply not gathered
    assert [source.url for source in dossier.sources] == [
        "https://stripe.com",
        "https://stripe.com/about",
        "https://stripe.com/careers",
    ]
    by_type = {fact.fact_type: fact for fact in dossier.facts}
    assert set(by_type) == {"company_description", "business_model", "hiring_status", "product"}
    description = by_type["company_description"]
    assert (description.provider, description.model) == ("gemini", "gemini-3.5-flash-lite")
    assert [(e.source_url, e.excerpt) for e in description.evidence] == [
        ("https://stripe.com/about", "Stripe is a technology company.")
    ]
    # Survives the JSONB round trip research_runs.raw_response makes.
    assert CompanyDossier.model_validate(dossier.model_dump(mode="json")) == dossier


async def test_source_provenance_is_kept_and_defaults_to_the_crawler():
    documents = [
        _doc(HOME_ID, "https://stripe.com", "home", "Stripe", acquired_via="olostep"),
        _doc(ABOUT_ID, "https://stripe.com/about", "about", "About"),
    ]
    sourcing = Sourcing(
        httpx.Response(202, json=run_body("completed")),
        httpx.Response(200, json=results_body(facts=[], documents=documents)),
    )

    dossier = await research(sourcing)

    assert [s.acquired_via for s in dossier.sources] == ["olostep", "crawler"]


async def test_a_stub_run_with_no_facts_maps_to_sources_only():
    sourcing = Sourcing(
        httpx.Response(202, json=run_body("completed")),
        httpx.Response(200, json=results_body(facts=[])),
    )

    dossier = await research(sourcing)

    assert dossier.facts == []
    assert dossier.profile is None
    assert len(dossier.sources) == 3
    # A careers page but no hiring statement: unknown, never "not hiring",
    # and the careers page itself is still reported.
    assert dossier.hiring.is_hiring is None
    assert dossier.hiring.careers_url == "https://stripe.com/careers"
    assert dossier.errors == {}
    assert set(dossier.not_collected) == {"hiring", "people"}
    assert dossier.not_collected["hiring"] == sr.HIRING_NOT_STATED


async def test_a_negative_hiring_statement_is_not_hiring():
    sourcing = Sourcing(
        httpx.Response(202, json=run_body("completed")),
        httpx.Response(
            200,
            json=results_body(
                facts=[_fact("hiring_status", {"text": "We have no open roles."}, CAREERS_ID)]
            ),
        ),
    )

    dossier = await research(sourcing)

    assert dossier.hiring.is_hiring is False  # a negative statement is a finding
    assert "hiring" not in dossier.errors and "hiring" not in dossier.not_collected


async def test_no_homepage_or_careers_page_is_reported_as_failed_sources():
    sourcing = Sourcing(
        httpx.Response(202, json=run_body("completed")),
        httpx.Response(
            200,
            json=results_body(
                facts=[], documents=[_doc(ABOUT_ID, "https://stripe.com/about", "about", "A")]
            ),
        ),
    )
    events: list = []

    dossier = await research(sourcing, events)

    assert set(dossier.errors) == {"homepage"}  # the one real failure
    assert set(dossier.not_collected) == {"hiring", "people"}
    assert dossier.partial is True
    assert dossier.homepage is None and dossier.hiring is None
    assert {(e["source"], e["status"]) for e in events if e["type"] == "source"} == {
        ("homepage", "failed"),
        ("hiring", "not_collected"),
        ("news", "done"),
        ("people", "not_collected"),
    }


# --- idempotency, duplicates, failure and retry -----------------------


async def test_the_request_id_is_one_per_domain_per_hour():
    assert sr.request_id_for("stripe.com", now=NOW) == REQUEST_ID
    later = datetime(2026, 10, 23, 14, 59, tzinfo=UTC)
    assert sr.request_id_for("stripe.com", now=later) == REQUEST_ID
    next_hour = datetime(2026, 10, 23, 15, 0, tzinfo=UTC)
    assert sr.request_id_for("stripe.com", now=next_hour) != REQUEST_ID
    assert sr.request_id_for("acme.com", now=NOW) != REQUEST_ID


async def test_a_duplicate_submission_reuses_the_same_sourcing_run():
    """Sourcing answers a seen request_id with the existing run; the second
    research here sends the same id and gets the same run back."""
    first = Sourcing(
        httpx.Response(202, json=run_body("completed")),
        httpx.Response(200, json=results_body()),
    )
    second = Sourcing(
        httpx.Response(200, json=run_body("completed")),
        httpx.Response(200, json=results_body()),
    )

    one = await research(first)
    two = await research(second)

    assert first.requests[0].content == second.requests[0].content
    assert one.sourcing_run_id == two.sourcing_run_id == str(RUN_ID)


async def test_a_retryable_failure_is_retried_under_the_same_run():
    sourcing = Sourcing(
        httpx.Response(200, json=run_body("failed", error="deadline_exceeded")),
        httpx.Response(202, json=run_body("pending")),
        httpx.Response(200, json=run_body("completed")),
        httpx.Response(200, json=results_body()),
    )

    dossier = await research(sourcing)

    assert sourcing.paths()[1] == f"POST /v1/company-research/{RUN_ID}/retry"
    assert dossier.sourcing_run_id == str(RUN_ID)


@pytest.mark.parametrize("code", ["discovery_failed", "unexpected_error"])
async def test_a_permanent_failure_is_not_retried(code):
    sourcing = Sourcing(httpx.Response(200, json=run_body("failed", error=code)))

    with pytest.raises(sr.SourcingResearchFailed, match=code):
        await research(sourcing)

    assert sourcing.paths() == ["POST /v1/company-research"]


async def test_a_run_that_fails_while_we_wait_is_a_failure():
    sourcing = Sourcing(
        httpx.Response(202, json=run_body("pending")),
        httpx.Response(200, json=run_body("failed", error="discovery_failed")),
    )

    with pytest.raises(sr.SourcingResearchFailed):
        await research(sourcing)


async def test_a_refused_retry_falls_back_to_the_runs_state():
    sourcing = Sourcing(
        httpx.Response(200, json=run_body("failed", error="abandoned")),
        httpx.Response(409, json={"error": {"code": "run_not_retryable", "message": "x"}}),
        httpx.Response(200, json=run_body("failed", error="abandoned")),
    )

    with pytest.raises(sr.SourcingResearchFailed, match="abandoned"):
        await research(sourcing)


async def test_sourcing_auth_failure_surfaces_as_an_error():
    sourcing = Sourcing(httpx.Response(401, json={"error": {"code": "unauthenticated"}}))

    with pytest.raises(sc.SourcingAuthError):
        await research(sourcing)


async def test_results_of_another_run_are_refused():
    other = {**results_body(), "run_id": str(uuid4())}
    sourcing = Sourcing(
        httpx.Response(202, json=run_body("completed")),
        httpx.Response(200, json=other),
    )

    with pytest.raises(sc.SourcingProtocolError):
        await research(sourcing)


# --- the routes on the sourcing backend --------------------------------


class FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


async def read_events(response):
    frames = [frame async for frame in response.body_iterator]
    return [json.loads(f.removeprefix("data: ")) for f in frames if f.startswith("data: ")]


@pytest.fixture
def sourcing_backend(monkeypatch):
    monkeypatch.setattr(settings, "research_backend", "sourcing")
    # The inline stream; the job-orchestrated one is tests/test_research_jobs.py.
    monkeypatch.setattr(settings, "research_orchestration", "inline")


async def test_the_stream_on_sourcing_speaks_the_frontend_contract(monkeypatch, sourcing_backend):
    company_id = uuid4()
    saved: dict = {}
    sourcing = Sourcing(
        httpx.Response(202, json=run_body("completed")),
        httpx.Response(200, json=results_body()),
    )

    async def research_via_sourcing(domain, *, on_progress=None, refresh=False):
        return await sr.run_sourcing_research(
            domain, client=sourcing.client(), on_progress=on_progress, now=NOW
        )

    async def no_credentials(*_a, **_k):
        return {}  # the user has no Apollo/Hunter connection

    async def fake_save(_db, *, user_id, goal_id, dossier):
        saved.update(user_id=user_id, dossier=dossier)
        return SimpleNamespace(id=company_id)

    def legacy(*_a, **_k):
        raise AssertionError("the legacy pipeline must not run")

    monkeypatch.setattr(companies, "async_session_factory", FakeSession)
    monkeypatch.setattr(companies, "research_via_sourcing", research_via_sourcing)
    monkeypatch.setattr(companies, "run_research", legacy)
    monkeypatch.setattr(companies.enrichment_service, "resolve_credentials", no_credentials)
    monkeypatch.setattr(companies.companies_service, "save_research_result", fake_save)
    user_id = uuid4()

    response = await companies.stream_research_domain(
        domain="https://Stripe.com/", user_id=user_id, provider=None
    )
    events = await read_events(response)

    assert events[0] == {"type": "phase", "phase": "verified"}
    assert events[-1] == {"type": "complete", "company_id": str(company_id)}
    for event in events[:-1]:
        if event["type"] == "phase":
            assert event["phase"] in PHASES
        elif event["type"] == "step":
            assert event["step"] in STEPS and event["status"] in {"running", "done"}
        else:
            assert event["type"] == "source" and event["source"] in SOURCES
            assert event["status"] in {"done", "failed", "not_collected"}
    assert saved["user_id"] == user_id
    assert saved["dossier"].domain == "stripe.com"
    assert saved["dossier"].facts


async def test_a_failed_sourcing_run_ends_the_stream_with_the_generic_error(
    monkeypatch, sourcing_backend
):
    async def failing(_domain, *, on_progress=None):
        on_progress({"type": "phase", "phase": "gathering"})
        raise sr.SourcingResearchFailed("discovery_failed")

    monkeypatch.setattr(companies, "async_session_factory", FakeSession)
    monkeypatch.setattr(companies, "research_via_sourcing", failing)

    response = await companies.stream_research_domain(
        domain="stripe.com", user_id=uuid4(), provider=None
    )
    events = await read_events(response)

    assert events[-1] == {"type": "error", "message": "Research could not complete."}
    assert "discovery_failed" not in json.dumps(events)  # internal codes stay server-side


async def test_the_sourcing_backend_needs_no_llm_provider(monkeypatch, sourcing_backend):
    def no_key():
        raise AssertionError("must not build an LLM provider")

    monkeypatch.setattr(companies, "get_llm_provider", no_key)
    assert companies.get_research_llm_provider() is None


async def test_the_legacy_backend_is_still_the_default(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(settings, "research_backend", "legacy")
    monkeypatch.setattr(companies, "get_llm_provider", lambda: sentinel)
    assert companies.get_research_llm_provider() is sentinel


async def test_sourcing_is_the_default_and_legacy_is_explicit():
    from app.core.settings import Settings

    assert Settings.model_fields["research_backend"].default == "sourcing"
    assert Settings.model_fields["match_discovery_backend"].default == "sourcing"
    assert Settings.model_fields["research_orchestration"].default == "job"


# --- company signals (news) and people ----------------------------------


def signal(signal_type, title, *, event=None, published=None, excerpt="quoted text"):
    dates = {}
    if event:
        dates["event_date"] = {"start": event, "precision": "day"}
    if published:
        dates["published_at"] = {"value": published, "source": "feed"}
    return {
        "id": str(uuid4()),
        "signal_type": signal_type,
        "title": title,
        "description": None,
        "provenance": {"claim_source": "company_statement"},
        "dates": dates,
        "source": {
            "url": f"https://stripe.com/newsroom/{title[:5]}",
            "publisher_host": "stripe.com",
        },
        "evidence": [{"kind": "excerpt", "excerpt": excerpt}],
        "currency": {"is_current": True},
    }


def hn_post(title, *, month, current=True):
    """A Hacker News hiring post as sourcing lists it: dated by its thread."""
    return {
        "id": str(uuid4()),
        "signal_type": "hiring_announcement",
        "title": title,
        "description": None,
        "provenance": {"claim_source": "self_posted_third_party_site", "provider": "hn_hiring"},
        "dates": {
            "event_date": {"start": month, "precision": "month", "basis": "thread_month"},
            "published_at": {"value": f"{month}T14:00:00Z", "source": "provider_item_time"},
        },
        "source": {
            "url": "https://news.ycombinator.com/item?id=4000",
            "publisher_host": "news.ycombinator.com",
        },
        "evidence": [{"kind": "body_text", "excerpt": title}],
        "currency": {"is_current": current},
    }


def listed(*signals):
    return httpx.Response(200, json={"domain": "stripe.com", "signals": list(signals)})


def completed_research():
    return (
        httpx.Response(202, json=run_body("completed")),
        httpx.Response(200, json=results_body(facts=[])),
    )


async def test_signals_become_the_news_with_their_evidence():
    signals = [
        signal("product_launch", "Stripe launches Billing v2", published="2026-09-01T10:00:00Z"),
        signal("funding", "Stripe raises Series J", event="2026-10-01", excerpt="raised $1B"),
    ]
    sourcing = Sourcing(
        *completed_research(),
        signals=[
            httpx.Response(202, json=collection_run(SIGNALS_RUN_ID, "pending")),
            httpx.Response(200, json=collection_run(SIGNALS_RUN_ID)),
            httpx.Response(200, json={"domain": "stripe.com", "signals": signals}),
        ],
    )

    dossier = await research(sourcing)

    assert [s.signal_type for s in dossier.signals] == ["funding", "product_launch"]  # newest first
    funding = dossier.signals[0]
    assert (funding.date, funding.date_kind, funding.excerpt) == (
        "2026-10-01",
        "event",
        "raised $1B",
    )
    assert dossier.signals[1].date_kind == "published"
    assert dossier.news.items[0].title == "Funding: Stripe raises Series J"
    assert dossier.news.items[0].link.startswith("https://stripe.com/newsroom/")
    assert "news" not in dossier.errors and "news" not in dossier.not_collected


async def test_switched_off_signals_are_not_covered_not_failed():
    sourcing = Sourcing(
        *completed_research(),
        signals=[
            httpx.Response(
                202, json=collection_run(SIGNALS_RUN_ID, "failed", error="collection_disabled")
            ),
            httpx.Response(200, json={"domain": "stripe.com", "signals": []}),
        ],
    )

    dossier = await research(sourcing)

    assert dossier.not_collected["news"] == "company news collection is turned off"
    assert "news" not in dossier.errors


async def test_a_signals_failure_is_recorded_and_the_dossier_stands():
    sourcing = Sourcing(
        *completed_research(),
        signals=[
            httpx.Response(
                202, json=collection_run(SIGNALS_RUN_ID, "failed", error="run_abandoned")
            ),
            httpx.Response(200, json={"domain": "stripe.com", "signals": []}),
        ],
    )

    dossier = await research(sourcing)

    assert dossier.errors["news"] == "company news collection failed (run_abandoned)"
    assert dossier.partial is True
    assert dossier.homepage is not None  # research still delivered


async def test_an_unreachable_signals_service_does_not_fail_the_dossier():
    sourcing = Sourcing(
        *completed_research(),
        # Three tries to collect, then three to read what is stored.
        signals=[httpx.Response(503, json={"error": {"code": "service_auth_unavailable"}})] * 6,
    )

    dossier = await research(sourcing)

    assert dossier.errors["news"].startswith("signals collection failed")


async def test_collection_turned_off_in_sourcing_is_not_collected_and_not_retried():
    sourcing = Sourcing(
        *completed_research(),
        # One response to collect (a retry would run out of canned answers),
        # then what is stored is still read.
        signals=[
            httpx.Response(503, json={"error": {"code": "signal_collection_disabled"}}),
            httpx.Response(200, json={"domain": "stripe.com", "signals": []}),
        ],
    )

    dossier = await research(sourcing)

    assert dossier.not_collected["news"] == "company news collection is turned off"
    assert "news" not in dossier.errors


async def test_stored_signals_are_read_even_when_company_news_is_off():
    sourcing = Sourcing(
        *completed_research(),
        signals=[
            httpx.Response(503, json={"error": {"code": "signal_collection_disabled"}}),
            listed(hn_post("Stripe | Backend Engineer | Remote", month="2026-10-01")),
        ],
    )

    dossier = await research(sourcing)

    assert dossier.not_collected["news"] == "company news collection is turned off"
    (post,) = dossier.signals
    assert (post.provider, post.claim_source, post.is_current) == (
        "hn_hiring",
        "self_posted_third_party_site",
        True,
    )
    assert (post.date, post.date_kind, post.date_precision) == ("2026-10-01", "event", "month")


async def test_a_current_hn_hiring_post_becomes_the_outreach_hook():
    sourcing = Sourcing(
        *completed_research(),
        signals=[
            httpx.Response(202, json=collection_run(SIGNALS_RUN_ID)),
            listed(
                hn_post("Stripe | Engineer", month="2026-09-01"),
                hn_post("Stripe | Engineer, Designer", month="2026-10-01"),
            ),
        ],
    )

    dossier = await research(sourcing)

    assert dossier.profile is not None
    assert dossier.profile.why_reach_out_now == (
        'Hiring: posted in the Hacker News "Who is hiring?" thread for October 2026.'
    )


@pytest.mark.parametrize(
    "signals",
    [
        [hn_post("Stripe | Engineer", month="2026-07-01", current=False)],
        [signal("hiring_announcement", "We are hiring 200 engineers", event="2026-10-01")],
        [],
    ],
)
async def test_no_hook_without_a_current_hn_hiring_post(signals):
    sourcing = Sourcing(
        *completed_research(),
        signals=[httpx.Response(202, json=collection_run(SIGNALS_RUN_ID)), listed(*signals)],
    )

    dossier = await research(sourcing)

    assert dossier.profile is None or dossier.profile.why_reach_out_now is None


async def test_a_hook_research_already_gave_is_kept():
    dossier = CompanyDossier(domain="stripe.com")
    dossier.profile = CompanyProfile(why_reach_out_now="Opened a Lisbon office.")
    listing = SourcingSignalList.model_validate(
        {"domain": "stripe.com", "signals": [hn_post("Stripe | Engineer", month="2026-10-01")]}
    )

    sr.apply_signals(dossier, ("ok", sr._SignalsRead(("ok", None), listing)))

    assert dossier.profile.why_reach_out_now == "Opened a Lisbon office."
    assert len(dossier.signals) == 1


def person(name, title, *, seniority="individual", function="engineering", channels=()):
    return {
        "id": str(uuid4()),
        "display_name": name,
        "affiliations": [
            {
                "kind": "staff",
                "roles": [
                    {
                        "title": title,
                        "function": function,
                        "seniority": seniority,
                        "evidence": [
                            {"page_url": "https://stripe.com/about", "excerpt": f"{name}, {title}"}
                        ],
                    }
                ],
                "evidence": [],
            }
        ],
        "channels": list(channels),
    }


async def test_people_from_the_company_site_become_contacts_with_their_source():
    people = [
        person(
            "Cleo Founder",
            "CEO",
            seniority="founder",
            function="executive",
            channels=[
                {"kind": "email", "value": "cleo@stripe.com", "origin": "page_mailto"},
                {
                    "kind": "profile_link",
                    "value": "https://www.linkedin.com/in/cleo-founder-example",
                    "origin": "page_link",
                },
            ],
        ),
        person(
            "Ada Recruiter", "Head of Talent", seniority="head_or_director", function="recruiting"
        ),
        person("Vee Pee", "VP Engineering", seniority="vp"),
        person("Ivy Engineer", "Engineer"),
    ]
    sourcing = Sourcing(
        *completed_research(),
        people=[
            httpx.Response(202, json=collection_run(PEOPLE_RUN_ID)),
            httpx.Response(200, json={"domain": "stripe.com", "people": people}),
        ],
    )

    dossier = await research(sourcing)

    roles = {p.name: p.role_category.value for p in dossier.people.people}
    assert roles == {
        "Cleo Founder": "founder",
        "Ada Recruiter": "recruiter",
        "Vee Pee": "executive",
        "Ivy Engineer": "employee",
    }
    ceo = dossier.people.people[0]
    assert (ceo.title, ceo.email, ceo.linkedin_url, ceo.source) == (
        "CEO",
        "cleo@stripe.com",
        "https://www.linkedin.com/in/cleo-founder-example",
        "company-site",
    )
    assert dossier.sourced_people[0].page_url == "https://stripe.com/about"
    assert dossier.sourced_people[0].excerpt == "Cleo Founder, CEO"
    assert "people" not in dossier.not_collected


async def test_only_addresses_the_page_published_are_kept():
    people = [
        person(
            "No Guess",
            "Engineer",
            channels=[{"kind": "email", "value": "guess@stripe.com", "origin": "inferred"}],
        )
    ]
    sourcing = Sourcing(
        *completed_research(),
        people=[
            httpx.Response(202, json=collection_run(PEOPLE_RUN_ID)),
            httpx.Response(200, json={"domain": "stripe.com", "people": people}),
        ],
    )

    dossier = await research(sourcing)

    assert dossier.people.people[0].email is None


async def test_a_suppressed_domain_lists_no_people():
    sourcing = Sourcing(
        *completed_research(),
        people=[httpx.Response(409, json={"error": {"code": "domain_suppressed"}})],
    )

    dossier = await research(sourcing)

    assert dossier.not_collected["people"] == "this company asked not to have its people listed"
    assert dossier.people is None
    # Not researched, not "nothing stated": the company's pages were never read for people.
    assert dossier.coverage["people"].status == "not_researched"
    assert dossier.coverage["people"].reason == "this company asked not to have its people listed"


async def test_each_progress_change_becomes_one_step_event():
    events = []
    relay = sr._step_relay(events.append)

    def run(progress):
        return sr.SourcingResearchRun.model_validate(
            {
                "id": str(RUN_ID),
                "request_id": REQUEST_ID,
                "domain": "stripe.com",
                "status": "running",
                "created_at": "2026-11-02T09:00:00Z",
                "progress": progress,
            }
        )

    relay(run({"site": {"status": "running"}}))
    relay(run({"site": {"status": "running"}}))
    relay(run({"site": {"status": "done", "count": 8}, "jobs": {"status": "running"}}))

    assert events == [
        {"type": "step", "step": "site", "status": "running"},
        {"type": "step", "step": "site", "status": "done", "count": 8},
        {"type": "step", "step": "jobs", "status": "running"},
    ]


def _people_listing(coverage, people=()):
    return {"domain": "stripe.com", "coverage": coverage, "people": list(people)}


async def _research_with_people(listing):
    sourcing = Sourcing(
        *completed_research(),
        people=[
            httpx.Response(202, json=collection_run(PEOPLE_RUN_ID)),
            httpx.Response(200, json=listing),
        ],
    )
    return await research(sourcing)


async def test_pages_read_with_nobody_listed_is_none_listed_not_not_collected():
    dossier = await _research_with_people(
        _people_listing([{"provider": "site", "last_attempt_outcome": "succeeded"}])
    )

    assert dossier.people_status.state.value == "none_listed"
    # The older fields stay as they were.
    assert dossier.not_collected["people"] == "no team page naming people was found"
    # Pages were read and named nobody: not found, never "not researched".
    assert dossier.coverage["people"].status == "not_found"
    assert dossier.coverage["people"].reason == "nothing found on the pages read"


async def test_no_candidate_page_is_no_page():
    dossier = await _research_with_people(
        _people_listing([{"provider": "site", "last_attempt_outcome": "no_sources"}])
    )

    assert dossier.people_status.state.value == "no_page"
    assert dossier.coverage["people"].status == "not_found"
    assert dossier.coverage["people"].reason == "no team page was found"


async def test_people_found_is_found():
    dossier = await _research_with_people(
        _people_listing(
            [{"provider": "site", "last_attempt_outcome": "succeeded"}],
            [person("Ivy Engineer", "Engineer")],
        )
    )

    assert dossier.people_status.state.value == "found"
    assert dossier.coverage["people"].status in ("found_verified", "found_uncertain")
    assert dossier.coverage["people"].items == 1


async def test_a_listing_without_coverage_is_not_collected():
    dossier = await _research_with_people({"domain": "stripe.com", "people": []})

    assert dossier.people_status.state.value == "not_collected"
    assert dossier.coverage["people"].status == "not_researched"


async def test_a_suppressed_domain_has_the_suppressed_state():
    sourcing = Sourcing(
        *completed_research(),
        people=[httpx.Response(409, json={"error": {"code": "domain_suppressed"}})],
    )

    dossier = await research(sourcing)

    assert dossier.people_status.state.value == "suppressed"


async def test_a_failed_people_collection_has_the_failed_state():
    sourcing = Sourcing(
        *completed_research(),
        people=[
            httpx.Response(202, json=collection_run(PEOPLE_RUN_ID, "failed", error="run_abandoned"))
        ],
    )

    dossier = await research(sourcing)

    assert dossier.people_status.state.value == "failed"
    assert "people" in dossier.errors


async def test_an_address_the_page_published_is_marked_published_with_its_source_page():
    seen = "2026-11-20T08:00:00Z"
    listed = person(
        "Cleo Founder",
        "CEO",
        channels=[{"kind": "email", "value": "cleo@stripe.com", "origin": "page_mailto"}],
    )
    listed["affiliations"][0]["roles"][0]["evidence"][0]["observed_at"] = seen
    quiet = person("Ivy Engineer", "Engineer")

    dossier = await _research_with_people(_people_listing([], [listed, quiet]))

    cleo, ivy = dossier.people.people
    assert cleo.email_status.value == "published"
    assert cleo.source_url == "https://stripe.com/about"
    assert cleo.last_seen_at.isoformat().startswith("2026-11-20T08:00:00")
    assert (ivy.email, ivy.email_status, ivy.last_seen_at) == (None, None, None)


async def test_leadership_coverage_says_no_page_was_found_not_that_nothing_was_researched():
    dossier = CompanyDossier(
        domain="stripe.com",
        coverage={
            "leadership": ResearchCoverage(status="not_researched", reason="not collected"),
        },
    )

    sr._collection_coverage(dossier)

    assert dossier.coverage["leadership"].reason == "no leadership page was found"


async def test_named_leaders_fill_in_when_the_people_collector_found_nobody():
    from app.schemas.dossier import SourcedLeader
    from app.schemas.sourcing import SourcingPeopleList

    dossier = CompanyDossier(domain="veeam.com")
    dossier.leadership = [
        SourcedLeader(name="Dustin Driggs", title="Chief Financial Officer"),
        SourcedLeader(name="Lucy Hur", title="Chief People Officer"),
        SourcedLeader(name="Mika", title="General Manager"),
        SourcedLeader(name="John Jester"),
    ]
    sr.apply_people(dossier, ("ok", SourcingPeopleList(domain="veeam.com", people=[], coverage=[])))
    names = [person.name for person in dossier.people.people]
    assert names == ["Lucy Hur", "Dustin Driggs"]
    assert dossier.people_status.state != "not_found"
