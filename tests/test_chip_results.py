"""Chip results: scoring, the merge of intelligence and the job index, the
cache, live search and save. Every upstream is a fake and every company is
synthetic."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.core.errors import AppError
from app.db import companies as companies_db
from app.schemas.discover import (
    DiscoverQueryResultsOut,
    DiscoverResultItem,
    SaveResultItem,
    SaveResultsIn,
)
from app.schemas.intelligence import IntelligenceProfile
from app.schemas.sourcing import (
    SourcingDiscoveredCompany,
    SourcingDiscoveredPosting,
    SourcingOpportunities,
    SourcingOpportunity,
    SourcingOpportunityEvidence,
)
from app.services import chip_live_search as live
from app.services import discover_queries as svc
from app.services import intelligence_client as ic
from app.services import match_scoring as scoring
from tests.helpers import make_user

TODAY = date(2026, 5, 20)
PROFILE = IntelligenceProfile(
    target_roles=["Backend Engineer"],
    skills=["Java", "Spring", "Docker", "Kafka"],
    location="Berlin",
    work_preference=["remote"],
    followed_domains=[],
    years_experience=6,
)


def item(domain: str = "acme.example", title: str = "Backend Engineer", **fields: Any):
    values: dict[str, Any] = {
        "domain": domain,
        "signal_id": uuid4(),
        "signal_type": "hiring",
        "title": title,
        "url": f"https://jobs.example/{domain}",
        "excerpt": None,
        "score": 0.0,
        "reasons": [],
        "signal_count": 1,
    }
    return DiscoverResultItem(**{**values, **fields})


@pytest.fixture(autouse=True)
def _fresh_cache():
    svc._local.clear()
    yield
    svc._local.clear()


class FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.jobs: list[tuple[Any, ...]] = []

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.store[key] = value
        self.ttls[key] = ex or 0

    async def enqueue_job(self, *args: Any, **kwargs: Any) -> object:
        self.jobs.append((*args, kwargs))
        return object()


@pytest.fixture
def redis(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(svc, "get_arq_pool", lambda: fake)
    return fake


# --- scoring -----------------------------------------------------------------


def test_a_close_fresh_skilled_posting_scores_high_with_every_part_shown():
    posting = item(
        title="Senior Backend Engineer",
        excerpt="Java, Spring and Docker on Kafka",
        posting_date=TODAY,
    )
    score, reasons, meta = scoring.score_chip_result(posting, PROFILE, today=TODAY)
    assert score >= 90
    assert meta.matched_skills == ["Java", "Spring", "Docker", "Kafka"]
    assert meta.seniority == "Senior"
    assert meta.breakdown.freshness_score == 100
    assert meta.breakdown.freshness_detail == "Posted today"
    assert reasons


def test_an_unrelated_old_posting_scores_low():
    posting = item(title="Pastry Chef", posting_date=TODAY - timedelta(days=30))
    score, _, meta = scoring.score_chip_result(posting, PROFILE, today=TODAY)
    assert score < 20
    assert meta.matched_skills == []
    assert meta.breakdown.freshness_score == 0


def test_unknown_parts_count_as_half():
    bare = IntelligenceProfile(
        target_roles=[], skills=[], location=None, work_preference=[], followed_domains=[]
    )
    score, _, meta = scoring.score_chip_result(item(), bare, today=TODAY)
    assert score == 50
    assert meta.breakdown.role_score == 50


@pytest.mark.parametrize(
    ("title", "level"),
    [
        ("Junior Developer", "Junior"),
        ("Sr. Engineer", "Senior"),
        ("Staff Engineer", "Staff"),
        ("Principal Engineer", "Principal"),
        ("Engineering Lead", "Lead"),
        ("Developer", None),
    ],
)
def test_seniority_comes_only_from_the_title(title, level):
    assert scoring.seniority_from_title(title) == level


# --- merge and filters -------------------------------------------------------


def test_merge_keeps_the_higher_score_and_fills_its_gaps():
    low = item("a.example", score=0.4, posting_city="Berlin")
    high = item("a.example", score=0.9)
    other = item("b.example", score=0.5)
    merged = svc.merge_by_domain([high, other], [low], scored=True)
    assert [m.domain for m in merged] == ["a.example", "b.example"]
    assert merged[0].score == 0.9
    assert merged[0].posting_city == "Berlin"


def test_unscored_merge_prefers_intelligence():
    intel = item("a.example", score=0.2)
    index = item("a.example", score=0.8, posting_city="Oslo")
    merged = svc.merge_by_domain([intel], [index], scored=False)
    assert merged[0].score == 0.2
    assert merged[0].posting_city == "Oslo"


def test_available_filters_list_what_the_results_hold():
    items = [
        item("a.example", posting_city="Berlin", seniority="Senior", workplace_type="remote"),
        item(
            "b.example",
            posting_city="Oslo",
            matched_skills=["Java"],
            posting_date=date(2026, 5, 18),
        ),
        item("c.example", posting_date=date(2026, 5, 20)),
    ]
    out = svc.build_available_filters(items)
    assert out.locations == ["Berlin", "Oslo"]
    assert out.skills_found == ["Java"]
    assert out.seniority_levels == ["Senior"]
    assert out.work_modes == ["remote"]
    assert (out.date_range_start, out.date_range_end) == (date(2026, 5, 18), date(2026, 5, 20))


def test_chip_filters_become_an_opportunity_search():
    request = svc.index_request(
        {
            "role_keyword": ["backend", "java"],
            "keywords": "kafka",
            "city": "berlin",
            "country": "DE",
            "workplace": "remote",
            "days": 90,
        },
        20,
    )
    assert request.roles == ["backend", "java"]
    assert request.keywords == ["kafka"]
    assert request.locations == ["berlin", "Germany"]
    assert request.remote is True
    assert request.limit == 40


def test_a_chip_without_a_role_searches_for_its_keywords():
    assert svc.index_request({"keywords": "kafka"}, 20).roles == ["kafka"]


def test_a_chip_with_only_a_place_does_not_search_the_index():
    assert svc.index_request({"city": "berlin", "workplace": "remote"}, 20) is None


def test_an_opportunity_shows_its_best_opening():
    found = svc.opportunity_to_item(
        opportunity(
            "a.example",
            evidence("funding", title="A raised a seed round"),
            evidence("open_role", title="Old opening", url=None),
            evidence(
                "open_role",
                title="Backend Engineer",
                url="https://boards.example/a",
                locations=["Berlin"],
                countries=["DE"],
                workplace_type="remote",
                excerpt="Java and Kafka",
                event_at=datetime(2026, 5, 18, tzinfo=UTC),
            ),
        )
    )
    assert found.title == "Backend Engineer"
    assert found.url == "https://boards.example/a"
    assert found.signal_type == "job_posting"
    assert (found.posting_city, found.posting_country) == ("Berlin", "DE")
    assert (found.workplace_type, found.excerpt) == ("remote", "Java and Kafka")
    assert found.posting_date == date(2026, 5, 18)


def test_a_company_with_no_opening_or_hiring_post_is_not_a_job_result():
    only_funding = opportunity("a.example", evidence("funding", url="https://news.example/a"))
    assert svc.opportunity_to_item(only_funding) is None


# --- run_query ---------------------------------------------------------------


class FakeIntel:
    def __init__(self, items: list[DiscoverResultItem] | None, *, fail: bool = False) -> None:
        self.items, self.fail, self.calls = items or [], fail, 0

    def __call__(self) -> FakeIntel:
        return self

    async def query_results(self, user_id, filters, limit, profile):
        self.calls += 1
        if self.fail:
            raise ic.IntelligenceError("down")
        return DiscoverQueryResultsOut(
            personalized=True,
            applied_filters=filters,
            ignored_filters=[],
            matched=len(self.items),
            truncated=False,
            items=self.items,
        )

    async def aclose(self) -> None:
        return None


class FakeSourcing:
    def __init__(self, jobs: list[SourcingOpportunity] | None = None, *, fail=False) -> None:
        self.jobs, self.fail, self.requests = jobs or [], fail, []

    def __call__(self) -> FakeSourcing:
        return self

    async def search_opportunities(self, request):
        self.requests.append(request)
        if self.fail:
            raise svc.SourcingError("down")
        return SourcingOpportunities(items=self.jobs)

    async def aclose(self) -> None:
        return None


def evidence(kind: str, **fields: Any) -> SourcingOpportunityEvidence:
    return SourcingOpportunityEvidence(
        evidence_type=kind,
        tier="open_role",
        source="ats",
        observed_at=datetime.now(UTC),
        **{"title": "Backend Engineer", **fields},
    )


def opportunity(domain: str, *items: SourcingOpportunityEvidence) -> SourcingOpportunity:
    return SourcingOpportunity(domain=domain, tier="open_role", score=1.0, evidence=list(items))


def job(domain: str, title: str = "Backend Engineer", **fields: Any) -> SourcingOpportunity:
    city, mode = fields.pop("city", None), fields.pop("workplace_type", None)
    return opportunity(
        domain,
        evidence(
            "open_role",
            title=title,
            url=f"https://boards.example/{domain}",
            event_at=datetime.now(UTC),
            locations=[city] if city else [],
            workplace_type=mode,
        ),
    )


FILTERS: dict[str, Any] = {"role_keyword": "backend"}


async def run(intel, sourcing, redis=None, **kw):
    return await svc.run_query(
        uuid4(),
        "p-abc",
        profile=kw.pop("profile", PROFILE),
        filters=FILTERS,
        sourcing_factory=sourcing,
        intelligence_factory=intel,
        **kw,
    )


async def test_both_sources_are_merged_scored_and_ranked(redis):
    intel = FakeIntel([item("a.example", title="Pastry Chef")])
    sourcing = FakeSourcing([job("b.example", city="Berlin", workplace_type="remote")])
    out = await run(intel, sourcing)
    assert [i.domain for i in out.items] == ["b.example", "a.example"]
    assert out.items[0].score > out.items[1].score
    assert out.items[0].score_breakdown is not None
    assert out.available_filters is not None
    assert out.available_filters.locations == ["Berlin"]
    assert out.cached is False


async def test_one_source_down_still_answers_and_is_not_cached(redis):
    out = await run(FakeIntel(None, fail=True), FakeSourcing([job("b.example")]))
    assert [i.domain for i in out.items] == ["b.example"]
    assert redis.store == {}
    out = await run(FakeIntel([item("a.example")]), FakeSourcing(fail=True))
    assert [i.domain for i in out.items] == ["a.example"]


async def test_both_sources_down_is_a_503(redis):
    with pytest.raises(AppError) as err:
        await run(FakeIntel(None, fail=True), FakeSourcing(fail=True))
    assert err.value.status_code == 503


async def test_a_repeat_is_served_from_the_cache_until_refresh(redis):
    intel = FakeIntel([item("a.example")])
    sourcing = FakeSourcing()
    user = uuid4()

    async def call(**kw):
        return await svc.run_query(
            user,
            "p-abc",
            profile=PROFILE,
            filters=FILTERS,
            sourcing_factory=sourcing,
            intelligence_factory=intel,
            **kw,
        )

    first = await call()
    assert first.cached is False
    key = next(iter(redis.store))
    assert redis.ttls[key] == 3600
    assert (await call()).cached is True
    assert intel.calls == 1
    svc._local.clear()
    assert (await call()).cached is True
    assert (await call(refresh=True)).cached is False
    assert intel.calls == 2


async def test_the_cache_is_per_user(redis):
    intel = FakeIntel([item("a.example")])
    await run(intel, FakeSourcing())
    await run(intel, FakeSourcing())
    assert intel.calls == 2


# --- live search -------------------------------------------------------------


def company(domain: str, title: str, *, posted: datetime | None = None, posting: bool = True):
    return SourcingDiscoveredCompany(
        domain=domain,
        source="ats",
        resolution="ats",
        confidence="high",
        posting=SourcingDiscoveredPosting(
            title=title,
            url=f"https://boards.example/{domain}",
            city="Oslo",
            posted_at=posted,
            description="Java and Docker",
        )
        if posting
        else None,
    )


@pytest.fixture
def discovered(monkeypatch):
    seen: list[Any] = []

    async def discover(client, request):
        seen.append(request)
        return SimpleNamespace(candidates=discovered.candidates)

    discovered.candidates = []
    monkeypatch.setattr(live.match_discovery, "discover", discover)
    discovered.seen = seen
    return discovered


async def test_live_search_scores_and_stores_the_items_for_their_owner(redis, discovered):
    discovered.candidates = [
        company("a.example", "Pastry Chef"),
        company("b.example", "Backend Engineer", posted=datetime.now(UTC)),
        company("c.example", "x", posting=False),
    ]
    user = uuid4()
    run_id = await live.start(redis, user, {"role_keyword": ["backend"], "workplace": "remote"})
    assert (await live.read(redis, user, run_id)).status == "searching"
    assert redis.jobs[0][0] == "chip_live_search_job"

    await live.run(
        redis,
        user_id=user,
        run_id=run_id,
        filters={"role_keyword": ["backend"], "workplace": "remote"},
        profile=PROFILE,
        sourcing_factory=FakeSourcing(),
    )
    done = await live.read(redis, user, run_id)
    assert done.status == "done"
    assert [i.domain for i in done.items] == ["b.example", "a.example"]
    assert discovered.seen[0].remote is True
    assert discovered.seen[0].roles == ["backend"]
    assert (await live.read(redis, uuid4(), run_id)).status == "not_found"
    assert (await live.read(redis, user, uuid4())).status == "not_found"


async def test_live_search_with_nothing_to_search_finishes_empty(redis, discovered):
    user, run_id = uuid4(), uuid4()
    await live.run(
        redis, user_id=user, run_id=run_id, filters={"city": "Oslo"}, profile=None,
        sourcing_factory=FakeSourcing(),
    )  # fmt: skip
    assert (await live.read(redis, user, run_id)).status == "done"
    assert discovered.seen == []


async def test_a_failed_discovery_marks_the_run_failed(redis, monkeypatch):
    async def boom(client, request):
        raise live.match_discovery.DiscoveryFailed("timeout")

    monkeypatch.setattr(live.match_discovery, "discover", boom)
    user, run_id = uuid4(), uuid4()
    await live.run(
        redis, user_id=user, run_id=run_id, filters=FILTERS, profile=None,
        sourcing_factory=FakeSourcing(),
    )  # fmt: skip
    assert (await live.read(redis, user, run_id)).status == "failed"


def test_keywords_stand_in_when_a_chip_has_no_role():
    request = live.discovery_request(uuid4(), {"keywords": ["spring boot"], "country": "DE"})
    assert request is not None
    assert request.roles == ["spring boot"]
    assert request.locations == ["Germany"]


# --- save --------------------------------------------------------------------


def save_body(*domains: str, research: bool = False) -> SaveResultsIn:
    items = [SaveResultItem(domain=d, title="Engineer", fit_score=80) for d in domains]
    return SaveResultsIn(items=items, research=research)


async def test_save_adds_new_companies_and_skips_saved_ones(db_session, monkeypatch):
    user = await make_user(db_session, "save@chips.test")
    started: list[str] = []

    async def start(pool, *, user_id, goal_id, domain, refresh=False):
        started.append(domain)

    monkeypatch.setattr(svc.research_jobs, "start", start)
    monkeypatch.setattr(svc.settings, "research_backend", "sourcing")
    monkeypatch.setattr(svc.settings, "research_orchestration", "job")

    first = await svc.save_results(
        db_session, user, save_body("a.example", "b.example", research=True), redis=object()
    )
    assert (first.saved, first.already_saved, first.researching) == (2, 0, True)
    assert started == ["a.example", "b.example"]
    goal = await svc.job_seeker_service.find_default_goal(db_session, user_id=user)
    saved = await companies_db.list_domains(db_session, user_id=user, goal_id=goal.id)
    assert saved >= {"a.example", "b.example"}

    again = await svc.save_results(
        db_session, user, save_body("a.example", "c.example", research=True), redis=object()
    )
    assert (again.saved, again.already_saved) == (1, 1)
    assert started[2:] == ["c.example"]


async def test_save_without_the_job_backend_still_saves_but_does_not_research(
    db_session, monkeypatch
):
    user = await make_user(db_session, "save2@chips.test")
    monkeypatch.setattr(svc.settings, "research_backend", "legacy")
    out = await svc.save_results(db_session, user, save_body("d.example", research=True))
    assert (out.saved, out.researching) == (1, False)


def test_save_input_is_validated():
    with pytest.raises(ValueError):
        SaveResultItem(domain="a.example", url="javascript:alert(1)")
    with pytest.raises(ValueError):
        SaveResultItem(domain="a.example", fit_score=101)
    with pytest.raises(ValueError):
        SaveResultsIn(items=[])
