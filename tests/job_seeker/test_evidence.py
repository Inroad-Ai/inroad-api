# ruff: noqa: F401, F811 - the imported sourcing_backends fixture is requested by name
"""The opportunity index beside discovery: converted to discovery's shape,
judged by the same fit check, never failing a run, off unless flagged."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.core.settings import settings as api_settings
from app.models.company import Company
from app.pipelines.job_seeker.core.evidence import request_from, to_candidates
from app.schemas.sourcing import SourcingDiscoveryRequest, SourcingOpportunity
from app.services import match_discovery as md
from app.services.sourcing_client import SourcingClient
from tests.helpers import make_user
from tests.test_match_discovery import (  # the real graph, sourcing mocked at HTTP
    PROFILE,
    Discovery,
    _candidate,
    _run_graph,
    _use,
    sourcing_backends,
)

NOW = datetime.now(UTC)


def _evidence(kind, title, *, url="https://x.example/1", **kw):
    return {
        "evidence_type": kind,
        "tier": {"open_role": "open_role", "hiring_post": "likely_hiring"}.get(
            kind, "early_signal"
        ),
        "source": kw.pop("source", "ats:ashby" if kind == "open_role" else "signal:hn_hiring"),
        "title": title,
        "url": url,
        "observed_at": NOW.isoformat(),
        "event_at": kw.pop("event_at", (NOW - timedelta(days=3)).isoformat()),
        "locations": kw.pop("locations", ["Remote - Worldwide"]),
        "countries": kw.pop("countries", []),
        "workplace_type": kw.pop("workplace_type", "remote"),
        **kw,
    }


def _item(domain, *evidence):
    return {"domain": domain, "tier": evidence[0]["tier"], "score": 100, "evidence": list(evidence)}


def test_open_roles_become_postings_and_hiring_posts_their_own_posting():
    converted = to_candidates(
        [
            SourcingOpportunity.model_validate(
                _item(
                    "roles.example",
                    _evidence("open_role", "Backend Engineer"),
                    _evidence("hiring_post", "Roles | We are hiring"),
                )
            ),
            SourcingOpportunity.model_validate(
                _item("post.example", _evidence("hiring_post", "Post | Backend Engineer | REMOTE"))
            ),
            SourcingOpportunity.model_validate(
                _item("money.example", _evidence("funding", "Raised a Series A", url=None))
            ),
        ]
    )
    by = {c.domain: c for c in converted.companies}
    assert set(by) == {"roles.example", "post.example"}  # funding alone is not a match
    assert (by["roles.example"].origin, by["roles.example"].verified_via) == (
        "index_open_role",
        "ats_proof",
    )
    assert by["roles.example"].posting.title == "Backend Engineer"
    assert (by["post.example"].origin, by["post.example"].verified_via) == (
        "hiring_post",
        "hiring_post",
    )
    assert converted.notes["roles.example"][0].startswith("Open role on their own job board")
    assert converted.notes["roles.example"][1].startswith("Hiring post on Hacker News")


def test_the_index_request_carries_only_discoverys_minimized_fields():
    discovery = md.discovery_request(PROFILE, run_id=__import__("uuid").uuid4(), wanted=5)
    sent = request_from(discovery, limit=15).model_dump()
    assert set(sent) == {
        "roles", "keywords", "locations", "remote", "onsite", "relocation",
        "relocation_places", "include_early", "limit",
    }  # fmt: skip
    assert "jane.doe@example.com" not in json.dumps(sent)
    assert "github.com" not in json.dumps(sent)
    assert isinstance(discovery, SourcingDiscoveryRequest)


class Index:
    """Sourcing with both discovery and the opportunity index."""

    def __init__(self, discovery: Discovery, *, items=(), status=200):
        self.discovery = discovery
        self.items = list(items)
        self.status = status
        self.searches: list[dict] = []

    def __call__(self, request):
        if request.url.path == "/v1/opportunities/search":
            self.searches.append(json.loads(request.content))
            if self.status != 200:
                code = "opportunity_index_disabled"
                return httpx.Response(self.status, json={"error": {"code": code}})
            return httpx.Response(200, json={"items": self.items, "searched_at": NOW.isoformat()})
        return self.discovery(request)


@pytest.fixture
def evidence_on(monkeypatch):
    monkeypatch.setattr(api_settings, "job_seeker_evidence_enabled", True)


@pytest.mark.asyncio
async def test_index_companies_are_matched_through_the_same_fit_check(
    db_session, monkeypatch, sourcing_backends, evidence_on
):
    owner = await make_user(db_session, "index-match@pipeline.test")
    sourcing = Index(
        Discovery([]),
        items=[
            _item("indexed.example", _evidence("open_role", "Backend Engineer")),
            # Onsite in another country: the fit check leaves it out.
            _item(
                "far.example",
                _evidence(
                    "open_role",
                    "Backend Engineer",
                    locations=["Berlin, Germany"],
                    countries=["DE"],
                    workplace_type="onsite",
                ),
            ),
        ],
    )
    _use(monkeypatch, sourcing)

    result = await _run_graph(db_session, owner)

    assert [c.domain for c in result["candidates"]] == ["indexed.example"]
    assert sourcing.searches and sourcing.searches[0]["roles"] == ["Backend Engineer"]
    [company_id] = result["saved_company_ids"]
    saved = await db_session.get(Company, company_id)
    assert saved.match_source == "index_open_role"
    assert saved.fit_reasons[0].startswith("Open role on their own job board")
    assert result["rejected"].get("fit.location", 0) >= 1


@pytest.mark.asyncio
async def test_a_company_both_find_can_match_on_the_index_posting(
    db_session, monkeypatch, sourcing_backends, evidence_on
):
    owner = await make_user(db_session, "index-merge@pipeline.test")
    # Discovery's posting for acme.com is only open in Germany; the index has
    # one open worldwide. The fitting one is the match.
    _use(
        monkeypatch,
        Index(
            Discovery(
                [_candidate("acme.com", ["Backend Engineer"], locations=("Berlin, Germany",))]
            ),
            items=[
                _item(
                    "acme.com",
                    _evidence("open_role", "Backend Engineer", url="https://jobs.acme.com/2"),
                )
            ],
        ),
    )
    result = await _run_graph(db_session, owner)
    [match] = result["candidates"]
    assert match.domain == "acme.com"
    assert match.matched_role_url == "https://jobs.acme.com/2"
    assert match.fit_reasons[0].startswith("Open role on their own job board")


@pytest.mark.asyncio
async def test_a_broken_index_costs_only_its_own_candidates(
    db_session, monkeypatch, sourcing_backends, evidence_on
):
    owner = await make_user(db_session, "index-down@pipeline.test")
    _use(monkeypatch, Index(Discovery([_candidate("acme.com", ["Backend Engineer"])]), status=503))
    result = await _run_graph(db_session, owner)
    assert [c.domain for c in result["candidates"]] == ["acme.com"]
    assert any("saved openings" in w for w in result["search_warnings"])


@pytest.mark.asyncio
async def test_an_unexpected_index_error_costs_only_its_own_candidates(
    db_session, monkeypatch, sourcing_backends, evidence_on
):
    owner = await make_user(db_session, "index-bug@pipeline.test")
    _use(monkeypatch, Index(Discovery([_candidate("acme.com", ["Backend Engineer"])])))

    async def broken(*args, **kwargs):
        raise ValueError("unexpected payload")

    monkeypatch.setattr(SourcingClient, "search_opportunities", broken)
    result = await _run_graph(db_session, owner)
    assert [c.domain for c in result["candidates"]] == ["acme.com"]
    assert any("saved openings" in w for w in result["search_warnings"])


@pytest.mark.asyncio
async def test_when_discovery_fails_the_index_still_answers(
    db_session, monkeypatch, sourcing_backends, evidence_on
):
    owner = await make_user(db_session, "index-only@pipeline.test")
    _use(
        monkeypatch,
        Index(
            Discovery([], status="failed", error="provider_unavailable"),
            items=[_item("indexed.example", _evidence("open_role", "Backend Engineer"))],
        ),
    )
    result = await _run_graph(db_session, owner)
    assert [c.domain for c in result["candidates"]] == ["indexed.example"]
    assert any("live company search failed" in w for w in result["search_warnings"])


@pytest.mark.asyncio
async def test_with_nothing_from_the_index_a_discovery_failure_still_fails_the_run(
    db_session, monkeypatch, sourcing_backends, evidence_on
):
    owner = await make_user(db_session, "index-empty@pipeline.test")
    _use(monkeypatch, Index(Discovery([], status="failed", error="collection_disabled")))
    with pytest.raises(md.DiscoveryFailed):
        await _run_graph(db_session, owner)


@pytest.mark.asyncio
async def test_off_by_default_the_index_is_never_asked(db_session, monkeypatch, sourcing_backends):
    # The developer's .env may turn it on; this is about the flag being off.
    monkeypatch.setattr(api_settings, "job_seeker_evidence_enabled", False)
    owner = await make_user(db_session, "index-off@pipeline.test")
    sourcing = Index(Discovery([_candidate("acme.com", ["Backend Engineer"])]))
    _use(monkeypatch, sourcing)
    result = await _run_graph(db_session, owner)
    assert sourcing.searches == []
    assert [c.domain for c in result["candidates"]] == ["acme.com"]
