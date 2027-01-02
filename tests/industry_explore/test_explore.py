"""Explore in inroad-api: the copy of what inroad-sourcing published, the
page reads, the question box and saved items. No network: the sourcing
client is a fake."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.errors import AppError
from app.db import saved_items as saved_db
from app.jobs.worker import WorkerSettings
from app.models.user import User
from app.pipelines.industry_explore.db import industries as industries_db
from app.pipelines.industry_explore.jobs import copy_industries as copy_job
from app.pipelines.industry_explore.schemas.sourcing import (
    IndustryDetail,
    IndustryVersion,
    IndustryVersionList,
    PublishedLatestFunding,
)
from app.pipelines.industry_explore.services import ask, copy, explore
from app.schemas.saved import SaveIn
from app.services import saved_items
from app.services.sourcing_client import SourcingUnavailable
from tests.helpers import make_user

TODAY = date(2026, 12, 18)


def _company(domain: str, name: str, problem: str | None, approach: str | None) -> dict:
    return {
        "domain": domain,
        "name": name,
        "sub_industry": "energy-storage",
        "problem": "Grid storage" if problem else None,
        "problem_slug": problem,
        "approach": approach,
        "one_line": f"{name} stores power.",
        "quote": f"{name} builds batteries for the grid.",
        "quote_url": f"https://{domain}/",
        "sources": [{"source": "yc", "url": None}],
        "role_words": ["engineer"],
        "software_roles_90d": 2,
        "funding_rounds_12m": 1,
        "hiring_posts_90d": 3,
    }


def _event(key: str, kind: str, day: date) -> dict:
    return {
        "key": key,
        "kind": kind,
        "title": f"{key} happened",
        "domain": "alpha.com",
        "company_name": "Alpha",
        "happened_on": day.isoformat(),
        "proof": "Their own page says so.",
        "source_url": "https://alpha.com/news",
        "source_name": "alpha.com",
        "found_on": day.isoformat(),
    }


def _detail(
    version: int,
    *,
    problems: list[str] = ("grid-storage",),  # type: ignore[assignment]
    events: list[dict] | None = None,
    slug: str = "climate-tech",
    name: str = "Climate tech",
) -> IndustryDetail:
    companies = [
        _company("alpha.com", "Alpha", "grid-storage", "Batteries"),
        _company("beta.com", "Beta", "grid-storage", None),
        _company("gamma.com", "Gamma", None, None),
    ]
    package: dict[str, Any] = {
        "schema_version": 1,
        "slug": slug,
        "name": name,
        "blurb": "Companies cutting emissions.",
        "summary": "Written by Introlee.",
        "sub_industries": [{"slug": "energy-storage", "name": "Energy storage"}],
        "counts": {
            "companies": 3,
            "funding_rounds_12m": 3,
            "hiring_posts_90d": None,
            "by_sub_industry": [
                {
                    "slug": "energy-storage",
                    "name": "Energy storage",
                    "companies": 3,
                    "funding_rounds_12m": 3,
                    "hiring_posts_90d": None,
                }
            ],
            "sources_note": "From YC and company sites.",
            "read_on": TODAY.isoformat(),
        },
        "companies": companies,
        "problems": [
            {
                "slug": p,
                "title": "Grid storage" if p == "grid-storage" else p.replace("-", " "),
                "summary": "Storing power for later.",
                "kind": "shared",
                "approaches": [
                    {
                        "slug": "batteries",
                        "name": "Batteries",
                        "domains": ["alpha.com"],
                        "software_roles_90d": 2,
                    }
                ],
                "domains": ["alpha.com", "beta.com"],
                "software_roles_90d": 4,
                "software_fit": "Alpha and Beta posted 4 software roles in the last 90 days.",
                "software_roles": [
                    {
                        "title": "Data Engineer",
                        "company_name": "Alpha",
                        "domain": "alpha.io",
                        "url": "https://boards.example/alpha/1",
                        "seen_on": "2026-12-01",
                    }
                ],
            }
            for p in problems
        ],
        "problems_shown_first": 3,
        "events": events if events is not None else [_event("e1", "funding", TODAY)],
        "people": [
            {
                "key": "p1",
                "name": "Ada Lovelace",
                "role": "Founder",
                "kind": "founder",
                "domain": "alpha.com",
                "company_name": "Alpha",
                "why": "Started Alpha.",
                "source": "yc",
            }
        ],
        "communities": [],
        "primer": {
            "status": "ready",
            "audience": "software",
            "written_on": TODAY.isoformat(),
            "sections": [
                {"heading": "What it is", "sentences": [{"text": "Storage.", "sources": [1]}]}
            ],
            "sources": [{"n": 1, "title": "Alpha", "url": "https://alpha.com/"}],
            "courses": [],
        },
        "missing": [],
        "notes": [],
    }
    return IndustryDetail.model_validate(
        {
            "slug": slug,
            "name": name,
            "version": version,
            "published_at": datetime(2026, 12, 18, 4, tzinfo=UTC).isoformat(),
            "totals": {"companies": 3, "funding_rounds_12m": 3, "problems": len(problems)},
            "package": package,
        }
    )


# --- the copy ---------------------------------------------------------------


async def test_a_copy_writes_every_table_and_never_steps_back(db_session):
    assert await industries_db.replace(db_session, _detail(1))
    assert not await industries_db.replace(db_session, _detail(1))
    assert not await industries_db.replace(db_session, _detail(0))

    page = await explore.get_industry(db_session, "climate-tech")
    assert page.companies_total == 3 and page.hiring_posts_90d is None
    assert [p.slug for p in page.problems] == ["grid-storage"]
    assert page.problems[0].company_count == 2
    assert page.primer_ready and page.version == 1


async def test_company_card_facts_and_counts_survive_the_copy(db_session):
    detail = _detail(1)
    alpha = detail.package.companies[0]
    alpha.founded_year = 2025
    alpha.team_size = 22
    alpha.country = "Pakistan"
    alpha.charge = "charges clinics per patient"
    alpha.charge_url = "https://alpha.com/pricing"
    alpha.latest_funding = PublishedLatestFunding(
        amount_usd=2_000_000, announced_on=date(2026, 7, 1), stage="seed", is_first=True
    )
    detail.package.counts.known_year = 3
    detail.package.counts.started_recent = 1
    detail.package.counts.by_sub_industry[0].known_year = 3
    detail.package.counts.by_sub_industry[0].started_recent = 1

    await industries_db.replace(db_session, detail)
    page = await explore.get_industry(db_session, "climate-tech")

    card = {c.domain: c for c in page.companies}["alpha.com"]
    assert card.founded_year == 2025
    assert card.team_size == 22
    assert card.country == "Pakistan"
    assert card.charge == "charges clinics per patient"
    assert card.charge_url == "https://alpha.com/pricing"
    assert card.latest_funding is not None
    assert card.latest_funding.amount_usd == 2_000_000 and card.latest_funding.is_first
    # A company that carried no facts keeps them null, never a guessed zero.
    gamma = {c.domain: c for c in page.companies}["gamma.com"]
    assert gamma.founded_year is None and gamma.latest_funding is None
    # The per-part counts the map sizes by ride along in the counts JSONB.
    assert page.sub_industries[0].known_year == 3
    assert page.sub_industries[0].started_recent == 1


async def test_count_history_tracks_each_version(db_session):
    v1 = _detail(1)
    v1.package.counts.companies = 3
    v1.package.counts.known_year = 2
    await industries_db.replace(db_session, v1)
    v2 = _detail(2)
    v2.package.counts.companies = 5
    v2.package.counts.known_year = 4
    v2.package.counts.started_recent = 2
    await industries_db.replace(db_session, v2)
    # Re-copying the same version adds no second snapshot.
    assert not await industries_db.replace(db_session, _detail(2))

    changes = await explore.get_changes(db_session, "climate-tech")
    assert [p.version for p in changes.history] == [2, 1]
    assert changes.current.companies == 5 and changes.current.started_recent == 2
    assert changes.previous is not None and changes.previous.companies == 3


async def test_changes_fall_back_to_live_counts_without_a_snapshot(db_session):
    from sqlalchemy import text

    await industries_db.replace(db_session, _detail(1))
    # Older copies may predate the history table; the page still opens.
    await db_session.execute(text("DELETE FROM industry_count_history"))
    changes = await explore.get_changes(db_session, "climate-tech")
    assert changes.previous is None
    assert changes.current.version == 1 and changes.current.companies == 3


async def test_a_newer_version_keeps_old_events_and_gone_problems(db_session):
    old_day = TODAY - timedelta(days=3)
    await industries_db.replace(db_session, _detail(1, events=[_event("old", "funding", old_day)]))
    newer = _detail(2, problems=["water-use"], events=[_event("new", "hiring", TODAY)])
    assert await industries_db.replace(db_session, newer)

    page = await explore.get_industry(db_session, "climate-tech")
    assert [p.slug for p in page.problems] == ["water-use"]
    gone = await explore.get_problem(db_session, "climate-tech", "grid-storage")
    assert gone.active is False  # a saved link still opens
    moving = await explore.get_moving(
        db_session, "climate-tech", kind=None, before=None, today=TODAY
    )
    assert [m.key for m in moving.items] == ["new", "old"]


async def test_the_problem_page_groups_companies_by_approach(db_session):
    await industries_db.replace(db_session, _detail(1))
    page = await explore.get_problem(db_session, "climate-tech", "grid-storage")
    assert [(a.name, [c.domain for c in a.companies]) for a in page.approaches] == [
        ("Batteries", ["alpha.com"])
    ]
    assert [c.domain for c in page.other_companies] == ["beta.com"]
    assert page.software_fit and "4 software roles" in page.software_fit
    assert [(r.title, r.company_name) for r in page.software_roles] == [("Data Engineer", "Alpha")]


async def test_industries_and_their_companies_come_in_bounded_pages(db_session):
    for slug, name in (("climate-tech", "Climate tech"), ("health-tech", "Health tech")):
        await industries_db.replace(db_session, _detail(1, slug=slug, name=name))
    await industries_db.replace(db_session, _detail(1, slug="agritech", name="Agritech"))

    first = await explore.list_industries(db_session, limit=2)
    assert [i.slug for i in first.industries] == ["agritech", "climate-tech"]
    assert (first.total, first.limit, first.offset, first.has_more) == (3, 2, 0, True)
    last = await explore.list_industries(db_session, limit=2, offset=2)
    assert [i.slug for i in last.industries] == ["health-tech"] and not last.has_more

    page = await explore.get_industry(db_session, "climate-tech", companies_limit=2)
    assert [c.domain for c in page.companies] == ["alpha.com", "beta.com"]
    assert page.companies_has_more and page.companies_total == 3
    rest = await explore.get_industry(
        db_session, "climate-tech", companies_limit=2, companies_offset=2
    )
    assert [c.domain for c in rest.companies] == ["gamma.com"] and not rest.companies_has_more


async def test_unknown_pages_are_404s(db_session):
    with pytest.raises(AppError) as missing:
        await explore.get_industry(db_session, "underwater-basket-weaving")
    assert missing.value.status_code == 404
    await industries_db.replace(db_session, _detail(1))
    with pytest.raises(AppError):
        await explore.get_problem(db_session, "climate-tech", "nope")


async def test_the_feed_opens_on_30_days_and_pages_to_older_days(db_session):
    events = [
        _event("today", "funding", TODAY),
        _event("hire", "hiring", TODAY - timedelta(days=2)),
        _event("older", "funding", TODAY - timedelta(days=90)),
    ]
    await industries_db.replace(db_session, _detail(1, events=events))
    first = await explore.get_moving(
        db_session, "climate-tech", kind=None, before=None, today=TODAY
    )
    assert [m.key for m in first.items] == ["today", "hire"]
    assert first.older_before == TODAY - timedelta(days=30)

    older = await explore.get_moving(
        db_session, "climate-tech", kind=None, before=first.older_before, today=TODAY
    )
    assert [m.key for m in older.items] == ["older"] and older.older_before is None

    funding = await explore.get_moving(
        db_session, "climate-tech", kind="funding", before=None, today=TODAY
    )
    assert [m.key for m in funding.items] == ["today"]


async def test_people_and_primer_read_from_the_copy(db_session):
    await industries_db.replace(db_session, _detail(1))
    people = await explore.get_people(db_session, "climate-tech")
    assert [p.name for p in people.people] == ["Ada Lovelace"]
    primer = await explore.get_primer(db_session, "climate-tech")
    assert primer.status == "ready" and primer.sections[0].sentences[0].sources == [1]


class _FakeClient:
    def __init__(self, details: dict[str, IndustryDetail], broken: set[str] = frozenset()):  # type: ignore[assignment]
        self.details = details
        self.broken = broken
        self.reads: list[str] = []

    async def list_versions(self) -> IndustryVersionList:
        return IndustryVersionList(
            industries=[
                IndustryVersion.model_validate(d.model_dump()) for d in self.details.values()
            ]
        )

    async def get_industry(self, slug: str) -> IndustryDetail:
        self.reads.append(slug)
        if slug in self.broken:
            raise SourcingUnavailable("down")
        return self.details[slug]


def _sessions(db_session):
    @asynccontextmanager
    async def session():
        yield db_session

    return session


async def test_the_copy_job_reads_only_newer_versions_and_survives_one_failure(db_session):
    await industries_db.replace(db_session, _detail(1))
    client = _FakeClient(
        {
            "climate-tech": _detail(1),
            "health-tech": _detail(1, slug="health-tech", name="Health tech"),
            "fintech-mena": _detail(1, slug="fintech-mena", name="Fintech in MENA"),
        },
        broken={"health-tech"},
    )
    report = await copy.copy_new_versions(_sessions(db_session), client)  # type: ignore[arg-type]
    assert "climate-tech" not in client.reads  # ours is already that version
    assert report["copied"] == ["fintech-mena@1"] and report["failed"] == ["health-tech"]
    listed = await explore.list_industries(db_session)
    assert [i.slug for i in listed.industries] == ["climate-tech", "fintech-mena"]


async def test_a_database_error_in_one_industry_never_stops_the_copy(db_session, monkeypatch):
    from sqlalchemy import text

    await db_session.commit()
    real_replace = industries_db.replace

    async def half_written(db, detail):
        written = await real_replace(db, detail)
        if detail.slug == "health-tech":
            await db.execute(text("SELECT 1 / 0"))
        return written

    monkeypatch.setattr(copy.industries_db, "replace", half_written)
    client = _FakeClient(
        {
            "health-tech": _detail(1, slug="health-tech", name="Health tech"),
            "fintech-mena": _detail(1, slug="fintech-mena", name="Fintech in MENA"),
        }
    )
    report = await copy.copy_new_versions(_sessions(db_session), client)  # type: ignore[arg-type]
    assert report["copied"] == ["fintech-mena@1"] and report["failed"] == ["health-tech"]
    listed = await explore.list_industries(db_session)
    assert [i.slug for i in listed.industries] == ["fintech-mena"]


async def test_the_copy_job_is_off_by_default_and_scheduled(monkeypatch):
    from app.core.settings import Settings, settings

    assert Settings.model_fields["explore_copy_enabled"].default is False
    monkeypatch.setattr(settings, "explore_copy_enabled", False)
    assert await copy_job.copy_industries({}) == {"enabled": False}
    assert [
        c
        for c in WorkerSettings.cron_jobs
        if getattr(c.coroutine, "scheduled_original", c.coroutine) is copy_job.copy_industries
    ]


# --- the question box -------------------------------------------------------


async def test_ask_matches_a_problem_an_industry_or_nothing(db_session):
    await industries_db.replace(db_session, _detail(1))
    found = await ask.ask(db_session, "who works on grid storage?")
    assert found.status == "found" and found.href == "/explore/climate-tech/grid-storage"

    hiring = await ask.ask(db_session, "Which climate companies are hiring?")
    assert hiring.href == "/explore/climate-tech/moving?kind=hiring"

    nothing = await ask.ask(db_session, "underwater basket weaving")
    assert nothing.status == "not_covered" and nothing.covered == ["Climate tech"]


def test_related_industries_share_companies_first_then_words():
    from app.pipelines.industry_explore.models.industry import Industry
    from app.pipelines.industry_explore.services.related import ranked

    def make(slug, name, subs=()):
        return Industry(slug=slug, name=name, blurb="", sub_industries=[{"name": s} for s in subs])

    goal = make("ai-video", "AI video", ["Video generation"])
    others = [
        goal,
        make("media", "Media production", ["Video editing"]),
        make("ai-infrastructure", "AI infrastructure"),
        make("coffee", "Coffee"),
    ]
    found = ranked(goal, others, {"ai-infrastructure": 3})
    assert [(r.slug, r.why) for r in found] == [
        ("ai-infrastructure", "3 companies in both"),
        ("media", "Also about video"),
    ]


def test_ask_needs_a_whole_name_not_one_shared_word():
    from app.pipelines.industry_explore.models.industry import Industry

    ai = Industry(slug="ai-infrastructure", name="AI infrastructure", sub_industries=[])
    assert ask.best_match("AI video", [ai], []) == (None, None)
    assert ask.best_match("who builds AI infrastructure?", [ai], [])[0] is ai
    assert ask.best_match("AI", [ai], []) == (None, None)
    assert ask.best_match("tell me about AI", [ai], []) == (None, None)
    assert ask.best_match("infrastructure for AI", [ai], [])[0] is ai


# --- saved items ------------------------------------------------------------


async def test_saving_is_idempotent_per_user_and_follow_is_for_people(db_session):
    me = await make_user(db_session, "explore-saver@example.com")
    other = await make_user(db_session, "explore-other@example.com")
    body = SaveIn(title="  Grid   storage ", href="/explore/climate-tech/grid-storage")

    first = await saved_items.save(
        db_session, user_id=me, kind="problem", key="climate-tech:grid-storage", body=body
    )
    again = await saved_items.save(
        db_session, user_id=me, kind="problem", key="climate-tech:grid-storage", body=body
    )
    assert first.saved_at == again.saved_at and first.title == "Grid storage"
    assert len((await saved_items.list_items(db_session, user_id=me)).items) == 1
    assert (await saved_items.list_items(db_session, user_id=other)).items == []

    with pytest.raises(AppError) as refused:
        await saved_items.save(
            db_session,
            user_id=me,
            kind="company",
            key="alpha.com",
            body=SaveIn(title="Alpha", href="/explore/climate-tech", relation="followed"),
        )
    assert refused.value.code == "not_followable"

    await saved_items.remove(
        db_session, user_id=other, kind="problem", key="climate-tech:grid-storage", relation="saved"
    )
    assert len((await saved_items.list_items(db_session, user_id=me)).items) == 1
    await saved_items.remove(
        db_session, user_id=me, kind="problem", key="climate-tech:grid-storage", relation="saved"
    )
    assert (await saved_items.list_items(db_session, user_id=me)).items == []


async def test_something_research_found_is_saved_with_the_page_it_came_from(db_session):
    me = await make_user(db_session, "saved-finding@explore.test")
    body = SaveIn(title="Climate prize", href="/saved", source_url="https://prize.example/2026")

    saved = await saved_items.save(db_session, user_id=me, kind="finding", key="k1", body=body)

    assert saved.source_url == "https://prize.example/2026"
    assert (await saved_items.list_items(db_session, user_id=me)).items == [saved]
    with pytest.raises(ValidationError):
        SaveIn(title="Bad", href="/saved", source_url="javascript:alert(1)")


async def test_saved_items_are_capped_per_person_and_the_list_says_when_cut(
    db_session, monkeypatch
):
    me = await make_user(db_session, "explore-cap@example.com")
    other = await make_user(db_session, "explore-cap-2@example.com")
    monkeypatch.setattr(saved_items, "MAX_SAVED_PER_USER", 2)

    def body(title: str) -> SaveIn:
        return SaveIn(title=title, href="/explore/climate-tech")

    for key in ("alpha.com", "beta.com"):
        await saved_items.save(db_session, user_id=me, kind="company", key=key, body=body(key))
    await saved_items.save(
        db_session, user_id=me, kind="company", key="alpha.com", body=body("again")
    )
    with pytest.raises(AppError) as full:
        await saved_items.save(
            db_session, user_id=me, kind="company", key="gamma.com", body=body("Gamma")
        )
    assert (full.value.status_code, full.value.code) == (409, "saved_limit")
    assert "up to 2 items" in full.value.message
    await saved_items.save(
        db_session, user_id=other, kind="company", key="gamma.com", body=body("Gamma")
    )

    whole = await saved_items.list_items(db_session, user_id=me)
    assert (len(whole.items), whole.total, whole.truncated) == (2, 2, False)
    monkeypatch.setattr(saved_items, "MAX_LISTED", 1)
    cut = await saved_items.list_items(db_session, user_id=me)
    assert (len(cut.items), cut.total, cut.truncated) == (1, 2, True)


async def test_two_saves_at_once_cannot_both_pass_the_cap(test_database_url, monkeypatch):
    """Each save runs in its own session, and counting is slowed down so both
    would read the same count if nothing made them wait for each other."""
    engine = create_async_engine(test_database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    email = f"explore-cap-race-{uuid.uuid4()}@example.com"
    monkeypatch.setattr(saved_items, "MAX_SAVED_PER_USER", 2)
    real_count = saved_db.count

    async def slow_count(db, *, user_id):
        found = await real_count(db, user_id=user_id)
        await asyncio.sleep(0.2)
        return found

    def body(title: str) -> SaveIn:
        return SaveIn(title=title, href="/explore/climate-tech")

    try:
        async with sessions() as setup:
            me = await make_user(setup, email)
            await saved_items.save(
                setup, user_id=me, kind="company", key="alpha.com", body=body("Alpha")
            )
        monkeypatch.setattr(saved_db, "count", slow_count)

        async def save(key: str) -> str:
            async with sessions() as session:
                try:
                    await saved_items.save(
                        session, user_id=me, kind="company", key=key, body=body(key)
                    )
                except AppError as err:
                    await session.rollback()
                    return err.code
                return "saved"

        results = await asyncio.gather(save("beta.com"), save("gamma.com"))
        assert sorted(results) == ["saved", "saved_limit"]
        async with sessions() as check:
            assert await real_count(check, user_id=me) == 2
    finally:
        async with sessions() as cleanup:
            await cleanup.execute(delete(User).where(User.email == email))
            await cleanup.commit()
        await engine.dispose()


def test_a_saved_link_must_stay_inside_the_app():
    with pytest.raises(ValueError):
        SaveIn(title="x", href="https://evil.example/")
    with pytest.raises(ValueError):
        SaveIn(title="x", href="//evil.example/")


async def test_the_home_feed_is_newest_news_until_you_follow_someone(db_session):
    from datetime import UTC, datetime

    from app.pipelines.industry_explore.services import feed

    other = {**_event("e2", "hiring", TODAY), "domain": "beta.com", "company_name": "Beta"}
    await industries_db.replace(
        db_session, _detail(1, events=[_event("e1", "funding", TODAY), other])
    )
    me = await make_user(db_session, "explore-feed@example.com")
    now = datetime(2026, 12, 18, tzinfo=UTC)

    fresh = await feed.get_feed(db_session, me, today=now)
    assert fresh.following == 0 and fresh.items == []
    assert {i.key for i in fresh.newest} == {"e1", "e2"}

    await saved_items.save(
        db_session,
        user_id=me,
        kind="person",
        key="p1",
        body=SaveIn(title="Ada Lovelace", href="/explore/climate-tech/people", relation="followed"),
    )
    mine = await feed.get_feed(db_session, me, today=now)
    assert mine.following == 1
    assert [(i.key, i.because, i.industry_name) for i in mine.items] == [
        ("e1", "You follow Ada Lovelace", "Climate tech")
    ]
    assert [i.key for i in mine.newest] == ["e2"]


async def test_the_routes_need_a_signed_in_user():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        paths = (await client.get("/openapi.json")).json()["paths"]
        for path in (
            "/api/explore",
            "/api/explore/feed",
            "/api/explore/climate-tech",
            "/api/saved",
        ):
            assert (await client.get(path)).status_code == 401
    for path in (
        "/api/explore/{industry}/problems/{problem}",
        "/api/explore/{industry}/people",
        "/api/explore/{industry}/moving",
        "/api/explore/{industry}/primer",
        "/api/explore/{industry}/state",
        "/api/saved/{kind}/{key}",
    ):
        assert path in paths

    def bounds(path: str) -> dict[str, dict]:
        params = paths[path]["get"]["parameters"]
        return {p["name"]: p["schema"] for p in params if p["in"] == "query"}

    assert bounds("/api/explore")["limit"]["maximum"] == explore.INDUSTRY_PAGE_MAX
    assert bounds("/api/explore/{industry}")["companies_limit"]["maximum"] == (
        explore.COMPANY_PAGE_MAX
    )
    assert "post" in paths["/api/explore/ask"]
    assert "post" in paths["/api/explore/industries"]
