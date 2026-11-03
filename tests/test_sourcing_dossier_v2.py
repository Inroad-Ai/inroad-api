"""The sourcing research dossier (schema v2) as this service reads it: the
shared contract fixture (also checked by inroad-sourcing against its own
schema), the mapping onto CompanyDossier, freshness and forced refresh, and
the explicit fallback to /results for a sourcing build without /dossier."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import httpx
import pytest

from app.schemas.dossier import CompanyDossier, ResearchCoverage
from app.schemas.sourcing import SourcingResearchDossier
from app.services import sourcing_client as sc
from app.services import sourcing_research as sr

pytestmark = pytest.mark.asyncio

FIXTURE = json.loads((Path(__file__).parent / "contract" / "research_dossier_v2.json").read_text())
RUN_ID = UUID(FIXTURE["run_id"])
NOW = datetime(2026, 10, 24, 9, 0, tzinfo=UTC)


def _run(status="completed", **extra):
    return {
        "id": str(RUN_ID),
        "request_id": "company-research:acme.com:2026102409",
        "domain": "acme.com",
        "status": status,
        "created_at": "2026-10-24T09:00:00Z",
        **extra,
    }


class Sourcing:
    def __init__(self, *, dossier=None, dossier_status=200, results=None, run=None):
        self.dossier = dossier if dossier is not None else FIXTURE
        self.dossier_status = dossier_status
        self.results = results
        self.run = run or _run()
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/v1/company-research" and request.method == "POST":
            return httpx.Response(202, json=self.run)
        if path.endswith("/dossier"):
            if self.dossier_status != 200:
                return httpx.Response(self.dossier_status, json={"error": {"code": "http_error"}})
            return httpx.Response(200, json=self.dossier)
        if path.endswith("/results"):
            return httpx.Response(200, json=self.results)
        collection = path.startswith(("/v1/company-signals", "/v1/company-people"))
        if collection and request.method == "POST":
            return httpx.Response(
                202,
                json={
                    **self.run,
                    "status": "failed",
                    "error": {"code": "collection_disabled", "message": "off"},
                },
            )
        return httpx.Response(404, json={"error": {"code": "not_found"}})

    def client(self) -> sc.SourcingClient:
        async def tokens(*, audience, scope):
            return "t"

        async def no_sleep(_):
            return None

        return sc.SourcingClient(
            "http://127.0.0.1:8001",
            tokens,
            http=httpx.AsyncClient(transport=httpx.MockTransport(self)),
            sleep=no_sleep,
        )

    def submitted(self) -> dict:
        return json.loads(self.requests[0].content)


async def _research(sourcing: Sourcing, **kwargs) -> CompanyDossier:
    return await sr.run_sourcing_research(
        "acme.com", client=sourcing.client(), poll_interval=0.01, now=NOW, **kwargs
    )


async def test_the_contract_fixture_parses_without_loss():
    parsed = SourcingResearchDossier.model_validate(FIXTURE)
    assert parsed.schema_version == sc.DOSSIER_SCHEMA_VERSION
    assert parsed.hiring.openings[0].availability == "listed_in_latest_complete_scan"
    assert parsed.usage[0].source == "provider_budget"


async def test_mapping_fills_the_report_from_evidence_only():
    dossier = await _research(Sourcing())

    assert dossier.research_backend == "sourcing"
    assert dossier.profile.what_it_does == "Acme builds delivery robots."
    assert dossier.profile.tech_stack == ["Rust"]
    # Nothing invented: no fact states funding, size or a reason to reach out.
    assert dossier.profile.funding is None and dossier.profile.why_reach_out_now is None
    assert [p.name for p in dossier.products] == ["Roadrunner"]
    assert dossier.products[0].source_url == "https://acme.com/products"
    assert [(leader.name, leader.title) for leader in dossier.leadership] == [
        ("Wile Coyote", "CEO")
    ]
    assert dossier.leadership[0].source_url == "https://acme.com/team"

    hiring = dossier.hiring
    assert hiring.is_hiring is True  # a current listing on the company's own board
    assert hiring.open_roles == 1  # the role missing from the latest scan is not counted
    assert hiring.sample_roles == ["Backend Engineer"]
    assert [p.title for p in hiring.role_postings] == ["Backend Engineer", "Old Role"]
    assert hiring.role_postings[0].remote is True
    assert [p.availability for p in hiring.role_postings] == [
        "listed_in_latest_complete_scan",
        "not_seen_in_latest_scan",
    ]
    assert hiring.careers_url == "https://boards.greenhouse.io/acme"
    assert hiring.company_careers_url == "https://acme.com/careers"

    assert dossier.coverage["leadership"].status == "found_verified"
    assert dossier.coverage["hiring"].status == "not_found"
    assert dossier.coverage["news"].status == "not_researched"  # collection is off
    assert {u.provider for u in dossier.provider_usage} == {"llm", "olostep"}
    assert {s.acquired_via for s in dossier.sources} == {"crawler", "olostep"}
    assert {f.fact_type for f in dossier.facts} >= {"product", "leader", "technology"}


async def test_truncated_openings_report_the_boards_count_not_the_page():
    body = json.loads(json.dumps(FIXTURE))
    body["hiring"].update(open_postings=140, openings_truncated=True)
    dossier = await _research(Sourcing(dossier=body))
    assert dossier.hiring.open_roles == 140


async def test_products_and_leaders_carry_no_borrowed_model_attribution():
    dossier = await _research(Sourcing())
    synthesized = [f for f in dossier.facts if f.fact_type in ("product", "leader")]
    assert synthesized and all(f.provider == "" and f.model == "" for f in synthesized)


async def test_no_listing_and_no_statement_is_unknown_not_negative():
    dossier_body = json.loads(json.dumps(FIXTURE))
    dossier_body["hiring"] = {"statements": [], "careers_pages": [], "boards": [], "openings": []}
    dossier = await _research(Sourcing(dossier=dossier_body))
    assert dossier.hiring is None
    assert "hiring" in dossier.not_collected


async def test_fresh_research_is_requested_and_reuse_is_reported():
    sourcing = Sourcing(run=_run(reused=True, request_id="company-research:acme.com:2026102308"))
    dossier = await _research(sourcing)
    assert sourcing.submitted()["max_age_seconds"] == 86400
    assert dossier.research_reused is True


async def test_forced_refresh_asks_for_new_research():
    sourcing = Sourcing(run=_run(request_id="company-research:acme.com:refresh:20261024090"))
    await _research(sourcing, refresh=True)
    body = sourcing.submitted()
    assert body["max_age_seconds"] == 0
    assert body["request_id"] == "company-research:acme.com:refresh:20261024090"


def _fresh_previous(*, failed: str | None = None) -> CompanyDossier:
    statuses = {
        source: ResearchCoverage(
            status="collection_failed" if source == failed else "found_verified",
            reason="previous result",
            fresh_until=datetime(2026, 10, 25, 9, tzinfo=UTC),
        )
        for source in ("homepage", "hiring", "news", "people")
    }
    return CompanyDossier(domain="acme.com", coverage=statuses, researched_at=NOW)


async def test_fresh_successful_categories_skip_every_sourcing_call():
    sourcing = Sourcing()
    dossier = await _research(sourcing, previous=_fresh_previous())

    assert dossier.research_reused is True
    assert sourcing.requests == []


async def test_only_the_failed_category_is_retried():
    sourcing = Sourcing()
    await _research(sourcing, previous=_fresh_previous(failed="news"))

    assert [request.url.path for request in sourcing.requests] == ["/v1/company-signals"]
    assert ":refresh:" in json.loads(sourcing.requests[0].content)["request_id"]


async def test_a_reused_run_may_carry_another_request_id_but_not_another_domain():
    sourcing = Sourcing(run=_run(reused=False, request_id="someone-else"))
    with pytest.raises(sc.SourcingProtocolError):
        await _research(sourcing)
    sourcing = Sourcing(run={**_run(reused=True), "domain": "evil.com"})
    with pytest.raises(sc.SourcingProtocolError):
        await _research(sourcing)


async def test_an_old_sourcing_without_the_dossier_route_falls_back_to_results():
    results = {
        "run_id": str(RUN_ID),
        "domain": "acme.com",
        "status": "completed",
        "documents": [],
        "facts": [],
    }
    sourcing = Sourcing(dossier_status=404, results=results)
    dossier = await _research(sourcing)
    paths = [r.url.path for r in sourcing.requests]
    assert f"/v1/company-research/{RUN_ID}/results" in paths
    assert dossier.research_backend == "sourcing"


async def test_another_dossier_version_is_refused():
    with pytest.raises(sc.SourcingProtocolError):
        await _research(Sourcing(dossier={**FIXTURE, "schema_version": 3}))
