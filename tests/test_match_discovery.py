"""Job matching on the sourcing backends: Stage A (public discovery in
inroad-sourcing, from a minimized request) and Stage B (personal ranking
here), end to end through the real graph with sourcing mocked at the HTTP
boundary. No LLM provider exists in these runs."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import httpx
import pytest

from app.core import config as research_config
from app.core.settings import settings as api_settings
from app.db import pipeline_run as pipeline_run_db
from app.models.company import Company
from app.pipelines import discover_candidates as discover_candidates_module
from app.pipelines import research_candidate as research_candidate_module
from app.pipelines.company_match_graph import build_company_match_graph
from app.pipelines.state import CompanyMatchState, ProfileSnapshot
from app.schemas.dossier import CompanyDossier
from app.schemas.sourcing import SourcingDiscoveredCompany
from app.services import companies as companies_service
from app.services import match_discovery as md
from app.services import matching as matching_service
from app.services import sourcing_client as sc
from app.services.match_suggestions import suggest
from app.services.preference_fit import Learned
from tests.goal_helpers import goal_for, goal_id_for
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio

PROFILE = ProfileSnapshot(
    target_roles=["Backend Engineer", "jane.doe@example.com"],
    work_preference=["Remote"],
    location="Lahore, Punjab, Pakistan",
    skills=["Python", "PostgreSQL", "https://github.com/jane", "Kafka"],
    work_history=[{"title": "Engineer", "company": "SecretCorp"}],
    summary="Private summary that must never leave inroad-api.",
)


def _candidate(domain, titles, *, snippet=None, locations=("Remote - Worldwide",), posting=True):
    return {
        "domain": domain,
        "company_name": domain.split(".")[0].title(),
        "source": "ats_board",
        "resolution": "board_site_link",
        "confidence": "high",
        "role_titles": titles,
        "posting": {
            "title": titles[0],
            "url": f"https://boards.greenhouse.io/{domain}/1",
            "locations": list(locations),
            "workplace_type": "remote",
        }
        if posting
        else None,
        "evidence": [
            {
                "url": f"https://boards.greenhouse.io/{domain}/1",
                "title": titles[0],
                "snippet": snippet,
            }
        ],
    }


async def test_the_request_carries_only_minimized_criteria():
    run_id = uuid4()
    request = md.discovery_request(PROFILE, run_id=run_id, wanted=5)
    body = json.dumps(request.model_dump())
    assert request.roles == ["Backend Engineer"]  # the email-shaped role is dropped
    assert request.keywords == ["Python", "PostgreSQL", "Kafka"]
    assert request.locations == ["Lahore", "Pakistan"]  # city and country only
    assert (request.remote, request.onsite, request.relocation) == (True, False, False)
    moving = PROFILE.model_copy(
        update={"work_preference": ["relocation"], "regions": ["canada", "worldwide", "uk"]}
    )
    assert md.discovery_request(moving, run_id=run_id, wanted=5).relocation_places == []
    several = PROFILE.model_copy(
        update={
            "work_preference": ["relocation"],
            "regions": ["canada", "uk", "us", "europe", "uae", "pakistan"],
        }
    )
    assert len(md.discovery_request(several, run_id=run_id, wanted=5).relocation_places) == 6
    assert request.exclude_domains == []  # saved companies are filtered here, never sent
    assert request.request_id == f"match:{run_id}"
    for private in ("SecretCorp", "Private summary", "jane", "Punjab"):
        assert private not in body


async def test_saved_companies_make_the_search_deeper_and_are_never_named():
    def asked(saved_count: int) -> int:
        request = md.discovery_request(PROFILE, run_id=uuid4(), wanted=5, saved_count=saved_count)
        assert request.exclude_domains == []
        return request.max_candidates

    assert [asked(n) for n in (0, 1, 15, 16, 200)] == [15, 30, 30, 45, 60]


async def test_ranking_keeps_only_postings_that_fit_and_explains_why():
    candidates = [
        SourcingDiscoveredCompany.model_validate(c)
        for c in (
            _candidate("sales.com", ["Account Executive"]),
            _candidate("us-only.com", ["Backend Engineer"], locations=["Remote - United States"]),
            _candidate("unproven.com", ["Backend Engineer"], posting=False),
            _candidate("plain.com", ["Backend Engineer"]),
            _candidate("best.com", ["Backend Engineer II"], snippet="Python and Kafka at scale"),
        )
    ]
    elsewhere = _candidate("other.com", ["Backend Engineer"], locations=["Remote - United States"])
    elsewhere["alternatives"] = [
        {
            "title": "Backend Engineer",
            "url": "https://other/2",
            "locations": ["Home based - Worldwide"],
        }
    ]
    candidates.append(SourcingDiscoveredCompany.model_validate(elsewhere))
    ranked = md.rank(candidates, PROFILE, wanted=5)
    assert [c.domain for c in ranked.candidates] == ["best.com", "other.com", "plain.com"]
    # The board's other posting fit where the searched one did not.
    assert ranked.candidates[1].matched_role_url == "https://other/2"
    assert ranked.candidates[0].matched_role_url == "https://boards.greenhouse.io/best.com/1"
    assert ranked.candidates[0].fit_reason.startswith("Remote, open to Pakistan")
    assert ranked.rejected == {"sales role": 1, "location": 1, "no_posting": 1}


async def test_a_job_in_person_elsewhere_comes_last_or_not_at_all():
    def there(domain, place, snippet=None):
        found = _candidate(domain, ["Backend Engineer"], snippet=snippet, locations=[place])
        found["posting"] |= {"workplace_type": "onsite", "country": "PK"}
        return SourcingDiscoveredCompany.model_validate(found)

    person = PROFILE.model_copy(
        update={"location": "Lahore, Pakistan", "work_preference": ["onsite"]}
    )
    ranked = md.rank(
        [
            there("town.com", "Sahiwal, Pakistan", "Python and Kafka at scale"),
            there("home.com", "Lahore, Pakistan"),
            there("away.com", "Karachi, Pakistan", "Python and Kafka at scale"),
        ],
        person,
        wanted=5,
    )
    assert [c.domain for c in ranked.candidates] == ["home.com", "town.com"]
    assert ranked.candidates[1].facts.gap == "In Sahiwal, not Lahore"
    assert ranked.rejected == {"in another city": 1}
    assert "in person in another city" in suggest(person, {"fit.in another city": 1})[0]


async def test_ranking_leaves_out_a_role_that_only_barely_matches(monkeypatch):
    company = SourcingDiscoveredCompany.model_validate(
        _candidate("plain.com", ["Backend Engineer"])
    )
    assert md.rank([company], PROFILE, wanted=5).candidates
    monkeypatch.setattr(md.match_score, "MIN_MATCH_SCORE", 101)
    ranked = md.rank([company], PROFILE, wanted=5)
    assert ranked.candidates == []
    assert ranked.rejected == {"weak fit": 1}


async def test_ranking_leaves_out_what_the_persons_ratings_ruled_out():
    php = _candidate("php.com", ["PHP Backend Engineer"])
    candidates = [
        SourcingDiscoveredCompany.model_validate(c)
        for c in (php, _candidate("py.com", ["Backend Engineer"]))
    ]

    ranked = md.rank(
        candidates, PROFILE, wanted=5, learned=Learned(avoid_skills=frozenset({"php"}))
    )

    assert [c.domain for c in ranked.candidates] == ["py.com"]
    assert ranked.rejected == {"ruled out by your ratings": 1}


async def test_ranking_leaves_out_postings_over_90_days_old():
    stale = _candidate("stale.com", ["Backend Engineer"])
    stale["posting"]["posted_at"] = "2020-01-01T00:00:00Z"
    candidates = [
        SourcingDiscoveredCompany.model_validate(c)
        for c in (stale, _candidate("new.com", ["Backend Engineer"]))
    ]

    ranked = md.rank(candidates, PROFILE, wanted=5)

    assert [c.domain for c in ranked.candidates] == ["new.com"]
    assert ranked.rejected == {"posted over 90 days ago": 1}


async def test_a_fresh_fitting_posting_wins_over_an_old_one_on_the_same_board():
    company = _candidate("mixed.com", ["Backend Engineer"])
    company["posting"]["posted_at"] = "2020-01-01T00:00:00Z"
    fresh = dict(company["posting"], title="Backend Engineer II", posted_at=None)
    company["alternatives"] = [fresh]

    ranked = md.rank([SourcingDiscoveredCompany.model_validate(company)], PROFILE, wanted=5)

    assert [c.domain for c in ranked.candidates] == ["mixed.com"]
    assert ranked.candidates[0].matched_role_title == "Backend Engineer II"
    assert ranked.rejected == {}


async def test_the_best_scoring_fitting_role_is_the_match_not_the_first_that_fits():
    company = _candidate("veeam.com", ["Backend Engineer"])
    company["posting"]["title"] = "Channel Systems Engineer"
    better = dict(company["posting"], title="Backend Engineer, Payments", url="https://x/2")
    company["alternatives"] = [better]

    ranked = md.rank([SourcingDiscoveredCompany.model_validate(company)], PROFILE, wanted=5)

    assert ranked.candidates[0].matched_role_title == "Backend Engineer, Payments"


async def test_a_failed_discovery_says_what_happened_in_words_a_user_can_read():
    assert "switched on" in md.DiscoveryFailed("collection_disabled").message
    unknown = md.DiscoveryFailed("something_new")
    assert unknown.code == "something_new"
    assert unknown.message == "The company search failed. Try again in a moment."


class Discovery:
    """Sourcing's discovery endpoints: pending once, then completed."""

    def __init__(self, candidates, *, status="completed", error=None):
        self.candidates = candidates
        self.status = status
        self.error = error
        self.requests: list[httpx.Request] = []

    def __call__(self, request):
        self.requests.append(request)
        body = {"id": str(RUN), "request_id": "", "status": "pending", "candidates": []}
        if request.method == "POST":
            body["request_id"] = json.loads(request.content)["request_id"]
            return httpx.Response(202, json=body)
        body.update(
            status=self.status,
            candidates=self.candidates,
            created_at="2026-10-31T10:00:00Z",
            started_at="2026-10-31T10:00:04Z",
            timings=[{"stage": "queries", "at_ms": 0, "ms": 900}],
        )
        if self.error:
            body["error"] = {"code": self.error, "message": "generic"}
        return httpx.Response(200, json=body)


RUN = uuid4()


@pytest.fixture
def sourcing_backends(monkeypatch, db_session):
    monkeypatch.setattr(api_settings, "match_discovery_backend", "sourcing")
    monkeypatch.setattr(api_settings, "research_backend", "sourcing")
    researched: list[str] = []

    async def fake_research(domain, **_kwargs):
        researched.append(domain)
        return CompanyDossier(domain=domain, research_backend="sourcing")

    monkeypatch.setattr(research_candidate_module, "research_via_sourcing", fake_research)

    @asynccontextmanager
    async def factory():
        yield db_session

    monkeypatch.setattr(research_candidate_module, "async_session_factory", factory)
    return researched


def _use(monkeypatch, discovery: Discovery) -> None:
    async def tokens(*, audience, scope):
        return "t"

    async def no_sleep(_):
        return None

    client = sc.SourcingClient(
        "http://127.0.0.1:8001",
        tokens,
        http=httpx.AsyncClient(transport=httpx.MockTransport(discovery)),
        sleep=no_sleep,
    )
    monkeypatch.setattr(discover_candidates_module.SourcingClient, "from_settings", lambda: client)


async def _run_graph(db_session, owner: UUID):
    run = await pipeline_run_db.create_pipeline_run(
        db_session,
        user_id=owner,
        goal_id=(await goal_for(db_session, owner)).id,
        kind="company_match",
    )
    state = CompanyMatchState(
        db=db_session,
        provider=None,
        pipeline_run_id=run.id,
        user_id=owner,
        goal_id=(await goal_for(db_session, owner)).id,
        profile=PROFILE,
    )
    return await build_company_match_graph().ainvoke(state)


async def test_matching_end_to_end_without_an_llm(db_session, monkeypatch, sourcing_backends):
    owner = await make_user(db_session, "match-sourcing@pipeline.test")
    discovery = Discovery(
        [
            _candidate("acme.com", ["Backend Engineer"], snippet="Python"),
            _candidate("beta.com", ["Backend Engineer II"]),
        ]
    )
    _use(monkeypatch, discovery)
    # One company: Stage B has to choose (and the test's one session cannot
    # serve concurrent research branches).
    monkeypatch.setattr(research_config.settings, "match_default_company_count", 1)

    result = await _run_graph(db_session, owner)

    assert sourcing_backends == ["acme.com"]  # Python in its listing: ranked first
    assert len(result["saved_company_ids"]) == 1
    assert result["candidates"][0].matched_role_title == "Backend Engineer"
    sent = json.loads(discovery.requests[0].content)
    assert sent["roles"] == ["Backend Engineer"]
    assert "summary" not in sent and "work_history" not in sent
    stages = {t["stage"]: t for t in result["timings"]}
    assert set(stages) == {"sourcing_discovery", "sourcing.queue", "sourcing.queries"}
    assert stages["sourcing.queue"]["ms"] == 4000
    assert stages["sourcing.queries"]["ms"] == 900

    # The match run shows the saved company and, once its research step has
    # saved onto it, the company as researched.
    [company_id] = result["saved_company_ids"]
    assert result["researched_company_ids"] == [company_id]
    latest = await matching_service.get_latest_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )
    assert (latest.matched_company_ids, latest.researched_company_ids) == (
        [company_id],
        [company_id],
    )
    saved = await db_session.get(Company, company_id)
    assert saved.fit_score is not None and 0 <= saved.fit_score <= 100
    assert saved.fit_reasons
    assert (saved.verified_via, saved.match_source) == ("ats_proof", "ats_search")


async def test_a_users_saved_companies_are_excluded_for_that_user_only(
    db_session, monkeypatch, sourcing_backends
):
    alice = await make_user(db_session, "alice-match@pipeline.test")
    bob = await make_user(db_session, "bob-match@pipeline.test")
    await companies_service.save_research_result(
        db_session,
        user_id=alice,
        dossier=CompanyDossier(domain="acme.com"),
        goal_id=await goal_id_for(db_session, alice),
    )
    alice_discovery = Discovery([_candidate("acme.com", ["Backend Engineer"])])
    _use(monkeypatch, alice_discovery)
    alice_result = await _run_graph(db_session, alice)
    assert alice_result["candidates"] == []
    # Filtered in the API: Alice's saved list never reaches sourcing.
    assert json.loads(alice_discovery.requests[0].content)["exclude_domains"] == []

    discovery = Discovery([_candidate("acme.com", ["Backend Engineer"])])
    _use(monkeypatch, discovery)
    bob_result = await _run_graph(db_session, bob)
    assert [c.domain for c in bob_result["candidates"]] == ["acme.com"]
    assert json.loads(discovery.requests[0].content)["exclude_domains"] == []


async def test_disabled_discovery_fails_the_run_instead_of_falling_back(
    db_session, monkeypatch, sourcing_backends
):
    owner = await make_user(db_session, "match-off@pipeline.test")
    _use(monkeypatch, Discovery([], status="failed", error="collection_disabled"))

    async def legacy_search(*_args, **_kwargs):
        raise AssertionError("the legacy Olostep path must not run")

    monkeypatch.setattr(discover_candidates_module, "search", legacy_search)
    with pytest.raises(md.DiscoveryFailed) as failure:
        await _run_graph(db_session, owner)
    assert failure.value.code == "collection_disabled"
    assert failure.value.status_code < 500
    assert "not switched on" in failure.value.message
    assert sourcing_backends == []


async def test_one_unreadable_candidate_does_not_fail_the_match(monkeypatch):
    from uuid import uuid4

    from app.pipelines import research_candidate as node
    from app.pipelines.state import MatchCandidate, ResearchCandidateInput
    from app.services.sourcing_client import SourcingNotConfigured
    from app.services.sourcing_research import SourcingResearchFailed

    monkeypatch.setattr(node.settings, "research_backend", "sourcing")
    state = ResearchCandidateInput.model_construct(
        db=None,
        provider=None,
        pipeline_run_id=uuid4(),
        user_id=uuid4(),
        company_id=uuid4(),
        candidate=MatchCandidate(domain="a.com"),
    )

    async def failed(domain):
        raise SourcingResearchFailed("no_pages")

    monkeypatch.setattr(node, "research_via_sourcing", failed)
    # The company stays saved, unresearched; the other matches go on.
    assert (await node._research_candidate.__wrapped__(state))["researched_company_ids"] == []

    async def unconfigured(domain):
        raise SourcingNotConfigured("no url")

    monkeypatch.setattr(node, "research_via_sourcing", unconfigured)
    with pytest.raises(SourcingNotConfigured):
        await node._research_candidate.__wrapped__(state)


async def test_profile_links_and_phone_numbers_never_leave_as_criteria():
    values = [
        "linkedin.com/in/jane-doe",
        "github.com/janedoe",
        "(415) 555-0134",
        "415-555-0134",
        "Node.js",
        "ASP.NET",
        "CI/CD",
        "ISO 27001",
    ]
    assert md._generic(values, limit=10, max_chars=40) == [
        "Node.js",
        "ASP.NET",
        "CI/CD",
        "ISO 27001",
    ]


class TwoSearches(Discovery):
    """Sourcing answers the first search and the widened one differently."""

    def __init__(self, first, widened):
        super().__init__(first)
        self.first, self.widened = first, widened
        self._pass = "first"

    def __call__(self, request):
        if request.method == "POST":
            self._pass = (
                "widened"
                if json.loads(request.content)["request_id"].endswith(".widened")
                else "first"
            )
        self.candidates = self.widened if self._pass == "widened" else self.first
        return super().__call__(request)


def _posts(discovery):
    return [json.loads(r.content) for r in discovery.requests if r.method == "POST"]


async def test_a_scan_that_finds_nothing_searches_again_with_adjacent_roles(
    db_session, monkeypatch, sourcing_backends
):
    owner = await make_user(db_session, "widen@pipeline.test")
    discovery = TwoSearches([], [_candidate("wide.com", ["Full Stack Engineer"], snippet="Python")])
    _use(monkeypatch, discovery)
    monkeypatch.setattr(research_config.settings, "match_default_company_count", 1)

    result = await _run_graph(db_session, owner)

    first, second = _posts(discovery)
    assert first["roles"] == ["Backend Engineer"]
    assert second["roles"] == ["Full Stack Engineer", "Software Engineer"]
    assert second["request_id"].endswith(".widened") and second["request_id"] != first["request_id"]
    assert [c.domain for c in result["candidates"]] == ["wide.com"]
    assert sourcing_backends == ["wide.com"]


async def test_a_scan_that_finds_a_fit_does_not_search_again(
    db_session, monkeypatch, sourcing_backends
):
    owner = await make_user(db_session, "no-widen@pipeline.test")
    discovery = TwoSearches([_candidate("acme.com", ["Backend Engineer"])], [])
    _use(monkeypatch, discovery)
    monkeypatch.setattr(research_config.settings, "match_default_company_count", 1)

    await _run_graph(db_session, owner)

    assert len(_posts(discovery)) == 1


async def test_widening_can_be_turned_off(db_session, monkeypatch, sourcing_backends):
    owner = await make_user(db_session, "widen-off@pipeline.test")
    discovery = TwoSearches([], [_candidate("wide.com", ["Full Stack Engineer"])])
    _use(monkeypatch, discovery)
    monkeypatch.setattr(api_settings, "match_widen_below", 0)

    result = await _run_graph(db_session, owner)

    assert len(_posts(discovery)) == 1
    assert result["candidates"] == []


async def test_the_widened_search_never_lowers_the_fit_rules(
    db_session, monkeypatch, sourcing_backends
):
    owner = await make_user(db_session, "widen-fit@pipeline.test")
    us_only = {"locations": ["Remote - United States"]}
    discovery = TwoSearches(
        [],
        [
            _candidate("us-only.com", ["Full Stack Engineer"], **us_only),
            _candidate("sales.com", ["Account Executive"]),
        ],
    )
    _use(monkeypatch, discovery)

    result = await _run_graph(db_session, owner)

    assert result["candidates"] == []
    latest = await matching_service.get_latest_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )
    assert latest.matched_company_ids == []
    assert any("Open to relocation" in line for line in latest.suggestions)
    assert latest.nudges and latest.nudges[0].action == "open_relocation"


async def test_a_company_the_first_search_saw_is_not_called_already_saved(
    db_session, monkeypatch, sourcing_backends
):
    owner = await make_user(db_session, "widen-seen@pipeline.test")
    us_only = _candidate("us-only.com", ["Backend Engineer"], locations=["Remote - United States"])
    discovery = TwoSearches([us_only], [us_only])
    _use(monkeypatch, discovery)

    await _run_graph(db_session, owner)

    latest = await matching_service.get_latest_match_run(
        db_session, user_id=owner, goal_id=(await goal_for(db_session, owner)).id
    )
    assert len(_posts(discovery)) == 2
    assert not any("already in your companies" in row.reason for row in latest.left_out)


def test_every_chosen_region_is_searched_not_just_four():
    from app.services.match_discovery import relocation_places

    regions = ["pakistan", "uae", "europe", "uk", "us", "canada"]

    assert relocation_places(regions) == [
        "Pakistan", "UAE", "Europe", "UK", "United States", "Canada",
    ]  # fmt: skip


def test_anywhere_searches_everywhere_even_with_other_regions_saved():
    from app.services.match_discovery import relocation_places

    assert relocation_places(["uk", "worldwide", "us"]) == []


def test_a_staffing_firm_is_not_a_match():
    from app.schemas.sourcing import SourcingDiscoveredCompany
    from app.services.match_discovery import is_agency

    def company(domain: str, name: str | None = None):
        return SourcingDiscoveredCompany.model_construct(domain=domain, company_name=name)

    assert is_agency(company("truetalentsolutionspartners.com"))
    assert is_agency(company("acme.io", "Acme Staffing"))
    assert not is_agency(company("supabase.com", "Supabase"))


async def test_every_ranked_match_carries_a_fit_score_and_where_it_came_from():
    best = _candidate("best.com", ["Backend Engineer II"], snippet="Python and Kafka at scale")
    best["origin"] = "index"
    best["verified_via"] = "ats_proof"
    plain = _candidate("plain.com", ["Backend Engineer"])
    ranked = md.rank(
        [SourcingDiscoveredCompany.model_validate(c) for c in (plain, best)], PROFILE, wanted=5
    )
    top, other = ranked.candidates
    assert (top.domain, top.match_source, top.verified_via) == ("best.com", "index", "ats_proof")
    assert other.match_source == "ats_search"  # no origin sent: derived from the source
    assert 0 <= other.fit_score <= top.fit_score <= 100
    assert top.fit_reasons and len(top.fit_reasons) <= 4


async def test_a_posting_description_counts_toward_the_skills_score():
    bare = _candidate("bare.com", ["Backend Engineer"])
    rich = _candidate("rich.com", ["Backend Engineer"])
    rich["posting"]["description"] = "We use Python, PostgreSQL and Kafka every day."
    ranked = md.rank(
        [SourcingDiscoveredCompany.model_validate(c) for c in (bare, rich)], PROFILE, wanted=5
    )
    scores = {c.domain: c.fit_score for c in ranked.candidates}
    assert scores["rich.com"] > scores["bare.com"]
    assert ranked.candidates[0].domain == "rich.com"


async def test_a_boardless_site_check_is_kept_and_scores_below_a_real_role():
    lead = _candidate("lead.com", ["Backend Engineer"], posting=False)
    lead.update(source="register", verified_via="domain_check", origin="register")
    role = _candidate("role.com", ["Backend Engineer"])
    ranked = md.rank(
        [SourcingDiscoveredCompany.model_validate(c) for c in (lead, role)], PROFILE, wanted=5
    )
    assert [c.domain for c in ranked.candidates] == ["role.com", "lead.com"]
    kept = ranked.candidates[1]
    assert kept.fit_score == md.REGISTER_LEAD_SCORE < ranked.candidates[0].fit_score
    assert (kept.verified_via, kept.match_source) == ("domain_check", "register")
    assert kept.matched_role_title is None and kept.fit_reasons
    assert "no_posting" not in ranked.rejected


async def test_another_city_is_listed_last_and_never_given_as_a_reason():
    person = PROFILE.model_copy(update={"location": "Lahore, Pakistan", "work_preference": []})
    far = _candidate("far.com", ["Backend Engineer"], locations=["Sialkot, Punjab, Pakistan"])
    near = _candidate("near.com", ["Backend Engineer"], locations=["Lahore, Pakistan"])
    for candidate in (far, near):
        candidate["posting"]["workplace_type"] = None
    far["posting"]["description"] = "We use Python, PostgreSQL and Kafka every day."
    ranked = md.rank(
        [SourcingDiscoveredCompany.model_validate(c) for c in (far, near)], person, wanted=5
    )
    assert [c.domain for c in ranked.candidates] == ["near.com", "far.com"]
    first, last = ranked.candidates
    assert last.fit_score > first.fit_score
    assert last.facts.gap == "In Sialkot, not Lahore"
    assert not any("Sialkot" in reason for reason in last.fit_reasons)
    assert any("Lahore" in reason for reason in first.fit_reasons)
