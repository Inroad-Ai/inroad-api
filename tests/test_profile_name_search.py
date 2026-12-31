"""Search by name: what is sent, what is kept, and that nothing reaches the profile
without a yes. Tavily answers through httpx.MockTransport: nothing leaves the test."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from app.core import rate_limit
from app.core.errors import AppError
from app.core.security import create_access_token
from app.core.settings import settings
from app.db.session import get_db
from app.jobs import expire_stale_runs
from app.main import app
from app.models.profile_name_match import ProfileNameMatch
from app.routers import profile_name_search as router
from app.schemas.profile import ProfileUpsert
from app.services import profile as profile_service
from app.services import profile_found, profile_name_search
from app.services.onboarding.sources import name_search
from app.services.onboarding.sources.name_search import Hit, Person
from tests.helpers import make_user

ADA = Person("Ada", "Lovelace", "Engines", "London")

LINKEDIN = {
    "url": "https://uk.linkedin.com/in/ada-l?trk=x",
    "title": "Ada Lovelace - Founder - Engines | LinkedIn",
    "content": "London",
}
PODCAST = {
    "url": "https://shows.example/ep/12?utm_source=mail#play",
    "title": "Episode 12: Ada Lovelace on engines that think",
    "content": "Ada Lovelace, founder of Engines, joins us.",
}
STRANGER = {
    "url": "https://choir.example/singers",
    "title": "Ada Lovelace, soprano",
    "content": "Ada Lovelace sings on Sundays in Leeds.",
}


class Tavily:
    def __init__(self, *results: dict, statuses: tuple[int, ...] = ()) -> None:
        self.results = list(results)
        self.statuses = list(statuses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status = self.statuses.pop(0) if self.statuses else 200
        return httpx.Response(status, json={"results": self.results})

    @property
    def http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))


@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setattr(settings, "profile_name_search_enabled", True)
    monkeypatch.setattr(settings, "tavily_api_key", "test-key")


async def _user(db_session, email="ada@example.com", **profile):
    user_id = await make_user(db_session, email)
    fields = {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": email,
        "location": "London, UK",
        **profile,
    }
    await profile_service.save_profile(db_session, user_id=user_id, data=ProfileUpsert(**fields))
    await profile_found.profile_edits.apply(
        db_session, user_id=user_id, columns={"company": "Engines Ltd"}
    )
    return user_id


def _hit(title: str, text: str = "", url: str = "https://page.example/a") -> Hit:
    return Hit(url=url, title=title, text=text)


def _picked(*hits: Hit, who: Person = ADA, own_hosts: set[str] = frozenset()) -> list[str]:
    return [m.url for m in name_search.pick(who, list(hits), own_hosts=set(own_hosts))]


# What counts as a possible match


def test_a_name_without_the_company_or_city_is_not_offered():
    assert _picked(_hit("Ada Lovelace, soprano", "Sings in Leeds")) == []
    assert _picked(_hit("Ada Lovelace, soprano", "Sings in London")) == ["https://page.example/a"]
    assert _picked(_hit("Engines: Ada", "Lovelace street, London")) == []


@pytest.mark.parametrize(
    "title",
    [
        "ADA  LOVELACE at Engines",
        "Ada M. Lovelace at Engines",
        "Ada King Noel Lovelace at Engines",
        "\u00c0da L\u00f3velace at Engines",
    ],
)
def test_the_same_name_written_another_way_still_counts(title):
    assert len(_picked(_hit(title))) == 1


@pytest.mark.parametrize(
    "title",
    [
        "Adam Lovelace at Engines",
        "Ada Lovelacey at Engines",
        "Ada and Grace Lovelace at Engines",
        "Ada of Lovelace at Engines",
    ],
)
def test_a_different_name_is_someone_else(title):
    assert _picked(_hit(title)) == []


def test_part_of_a_word_is_not_the_company():
    who = Person("Ada", "Lovelace", "Arc", None)
    assert _picked(_hit("Ada Lovelace on architecture"), who=who) == []


@pytest.mark.parametrize(
    "hit",
    [
        _hit("Ada Lovelace, Engines", url="https://www.spokeo.com/ada"),
        _hit("Ada Lovelace, Engines", url="https://m.facebook.com/ada"),
        _hit("Ada Lovelace, Engines", "She was arrested in London"),
        _hit("Ada Lovelace of Engines: obituary"),
        _hit("Ada Lovelace, Engines, ada@engines.example"),
        _hit("Ada Lovelace, Engines, +44 20 7946 0958"),
        _hit("Ada Lovelace, Engines", url="javascript:alert(1)"),
        _hit("Ada Lovelace, Engines", url="https://user:pass@page.example/"),
        _hit("Ada Lovelace, Engines", url="https://github.com/engines/tool"),
        _hit("Our team: Engines", "Ada Lovelace", url="https://www.linkedin.com/in/someone-else"),
    ],
)
def test_private_unsafe_and_misleading_pages_are_never_offered(hit):
    assert _picked(hit) == []


def test_their_own_site_is_not_offered_back():
    hit = _hit("Ada Lovelace, Engines", url="https://blog.ada.example/about")
    assert _picked(hit, own_hosts={"ada.example"}) == []


def test_profiles_come_first_and_one_page_is_listed_once():
    found = name_search.pick(
        ADA,
        [
            _hit("Ada Lovelace", "London", url="https://city.example/"),
            _hit("Ada Lovelace", "Engines", url="https://page.example/a?utm_source=x"),
            _hit("Ada Lovelace", "Engines", url="https://www.page.example/a/"),
            _hit("Ada Lovelace - Engines", url="https://uk.linkedin.com/in/ada-l?trk=x"),
        ],
        own_hosts=set(),
    )
    assert [(m.kind, m.url, m.reason) for m in found] == [
        ("linkedin", "https://www.linkedin.com/in/ada-l", "Mentions Engines"),
        ("page", "https://page.example/a", "Mentions Engines"),
        ("page", "https://city.example/", "Mentions London"),
    ]


@pytest.mark.parametrize(
    ("kind", "title", "expected"),
    [
        ("linkedin", "Ada", "LinkedIn"),
        ("page", "Episode 12: Ada", "Podcast"),
        ("page", "An interview with Ada", "Interview"),
        ("page", "Ada, keynote at PyCon", "Talk"),
        ("page", "Ada walks and talks", "Page"),
    ],
)
def test_a_page_is_labelled_by_its_title(kind, title, expected):
    assert name_search.label(kind, title) == expected


def test_a_name_alone_is_too_little_to_search():
    def who(**given):
        fields = {"first_name": "Ada", "last_name": "Lovelace", "company": None, "location": None}
        return name_search.person(**{**fields, **given})

    assert who() is None
    assert who(last_name="-", company="Engines") is None
    assert who(company="Engines Ltd.").detail == "Engines"
    assert who(location="London, UK").detail == "London"


# The search


async def test_only_the_name_and_one_detail_are_sent(db_session, switched_on):
    user_id = await _user(db_session)
    tavily = Tavily(LINKEDIN, PODCAST, STRANGER)

    before = await profile_name_search.get(db_session, user_id=user_id)
    out = await profile_name_search.search(db_session, user_id=user_id, http=tavily.http)

    assert before.sends == ["Ada Lovelace", "Engines"]
    assert sorted(json.loads(r.content)["query"] for r in tavily.requests) == [
        '"Ada Lovelace" Engines',
        '"Ada Lovelace" Engines talk podcast interview',
    ]
    for request in tavily.requests:
        sent = json.loads(request.content)
        assert set(sent) == {"query", "exact_match", "search_depth", "max_results"}
        assert sent["exact_match"] is True and sent["search_depth"] == "basic"
        assert request.headers["authorization"] == "Bearer test-key"
    assert [(m.label, m.url) for m in out.maybe] == [
        ("LinkedIn", "https://www.linkedin.com/in/ada-l"),
        ("Podcast", "https://shows.example/ep/12"),
    ]
    profile = await profile_service.get_profile(db_session, user_id=user_id)
    assert profile.linkedin_url is None


async def test_matches_never_reach_found_for_you_or_ask(db_session, switched_on):
    user_id = await _user(db_session)
    out = await profile_name_search.search(
        db_session, user_id=user_id, http=Tavily(LINKEDIN, PODCAST).http
    )

    found = await profile_found.get(db_session, user_id=user_id)
    await profile_found.decide(
        db_session, user_id=user_id, accept=[str(m.id) for m in out.maybe], dismiss=[]
    )

    assert found.suggestions == []
    profile = await profile_service.get_profile(db_session, user_id=user_id)
    assert profile.linkedin_url is None


async def test_it_is_off_without_the_switch_or_the_key(db_session, monkeypatch):
    user_id = await _user(db_session)
    tavily = Tavily(LINKEDIN)
    for enabled, key in ((False, "test-key"), (True, "")):
        monkeypatch.setattr(settings, "profile_name_search_enabled", enabled)
        monkeypatch.setattr(settings, "tavily_api_key", key)
        state = await profile_name_search.get(db_session, user_id=user_id)
        assert (state.status, state.sends) == ("off", [])
        with pytest.raises(AppError) as refused:
            await profile_name_search.search(db_session, user_id=user_id, http=tavily.http)
        assert refused.value.code == "name_search_off"
    assert tavily.requests == []


async def test_it_asks_for_a_company_or_city_before_spending_anything(
    db_session, switched_on, rate_limit_store
):
    user_id = await _user(db_session, location=None)
    await profile_found.profile_edits.apply(db_session, user_id=user_id, columns={"company": None})
    tavily = Tavily(LINKEDIN)

    assert (await profile_name_search.get(db_session, user_id=user_id)).status == "needs_details"
    with pytest.raises(AppError) as refused:
        await profile_name_search.search(db_session, user_id=user_id, http=tavily.http)

    assert refused.value.code == "name_search_needs_details"
    assert tavily.requests == [] and rate_limit_store.counts == {}


async def test_the_daily_allowance_covers_everyone(db_session, switched_on, monkeypatch):
    monkeypatch.setattr(settings, "profile_name_search_daily_cap", 1)
    first, second = await _user(db_session), await _user(db_session, "ada2@example.com")
    tavily = Tavily(PODCAST)

    await profile_name_search.search(db_session, user_id=first, http=tavily.http)
    with pytest.raises(AppError) as refused:
        await profile_name_search.search(db_session, user_id=second, http=tavily.http)

    assert refused.value.code == "name_search_spent" and len(tavily.requests) == 2


async def test_nothing_is_spent_when_the_allowance_cannot_be_counted(
    db_session, switched_on, monkeypatch
):
    class Down:
        async def increment(self, key, window_seconds):
            raise rate_limit.RateLimitStoreUnavailable("down")

    user_id = await _user(db_session)
    monkeypatch.setattr(rate_limit, "store", Down())
    tavily = Tavily(PODCAST)

    with pytest.raises(AppError) as refused:
        await profile_name_search.search(db_session, user_id=user_id, http=tavily.http)

    assert refused.value.code == "name_search_unavailable" and tavily.requests == []


async def test_one_failed_search_still_gives_the_other_answer(db_session, switched_on):
    user_id = await _user(db_session)
    out = await profile_name_search.search(
        db_session, user_id=user_id, http=Tavily(PODCAST, statuses=(500,)).http
    )
    assert len(out.maybe) == 1


@pytest.mark.parametrize("status", [401, 429, 432, 500])
async def test_a_failed_search_says_so_and_never_logs_the_name(
    db_session, switched_on, caplog, status
):
    user_id = await _user(db_session)
    caplog.set_level("DEBUG")

    with pytest.raises(AppError) as failed:
        await profile_name_search.search(
            db_session, user_id=user_id, http=Tavily(statuses=(status, status)).http
        )

    assert failed.value.code == "name_search_unavailable"
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("app")]
    assert ours and not any("Lovelace" in line or "test-key" in line for line in ours)


# The answers


async def test_a_yes_saves_and_a_no_forgets(db_session, switched_on):
    user_id = await _user(db_session)
    tavily = Tavily(LINKEDIN, PODCAST, {**PODCAST, "url": "https://other.example/ada"})
    out = await profile_name_search.search(db_session, user_id=user_id, http=tavily.http)
    linkedin, podcast, other = out.maybe

    decided = await profile_name_search.decide(
        db_session, user_id=user_id, yes=[linkedin.id, podcast.id], no=[other.id]
    )

    assert decided.profile.linkedin_url == "https://www.linkedin.com/in/ada-l"
    assert decided.search.maybe == []
    assert [m.url for m in decided.search.confirmed] == [podcast.url]
    refused = await db_session.scalar(
        select(ProfileNameMatch).where(ProfileNameMatch.id == other.id)
    )
    assert (refused.status, refused.url, refused.title, refused.reason) == (
        "refused",
        None,
        None,
        None,
    )
    again = await profile_name_search.search(db_session, user_id=user_id, http=tavily.http)
    assert again.maybe == [] and [m.id for m in again.confirmed] == [podcast.id]

    removed = await profile_name_search.decide(db_session, user_id=user_id, yes=[], no=[podcast.id])
    assert removed.search.confirmed == []


async def test_a_link_already_on_the_profile_is_never_replaced(db_session, switched_on):
    mine = "https://www.linkedin.com/in/the-real-ada"
    user_id = await _user(db_session)
    out = await profile_name_search.search(db_session, user_id=user_id, http=Tavily(LINKEDIN).http)
    await profile_found.profile_edits.apply(
        db_session, user_id=user_id, columns={"linkedin_url": mine}
    )

    decided = await profile_name_search.decide(
        db_session, user_id=user_id, yes=[out.maybe[0].id], no=[]
    )

    assert decided.profile.linkedin_url == mine and decided.search.maybe == []


async def test_two_profiles_on_one_site_cannot_both_be_theirs(db_session, switched_on):
    user_id = await _user(db_session)
    twin = {**LINKEDIN, "url": "https://www.linkedin.com/in/ada-two"}
    out = await profile_name_search.search(
        db_session, user_id=user_id, http=Tavily(LINKEDIN, twin).http
    )

    decided = await profile_name_search.decide(
        db_session, user_id=user_id, yes=[m.id for m in out.maybe], no=[]
    )

    assert decided.profile.linkedin_url == out.maybe[0].url


async def test_an_unanswered_page_is_gone_after_a_month(db_session, switched_on, monkeypatch):
    @asynccontextmanager
    async def same_session():
        yield db_session

    monkeypatch.setattr(expire_stale_runs, "async_session_factory", same_session)
    user_id = await _user(db_session)
    out = await profile_name_search.search(
        db_session,
        user_id=user_id,
        http=Tavily(PODCAST, {**PODCAST, "url": "https://b.example/"}).http,
    )
    await profile_name_search.decide(db_session, user_id=user_id, yes=[out.maybe[0].id], no=[])
    await db_session.execute(
        update(ProfileNameMatch).values(found_at=datetime.now(UTC) - timedelta(days=31))
    )
    await db_session.commit()

    state = await profile_name_search.get(db_session, user_id=user_id)
    report = await expire_stale_runs.expire_stale_runs({})

    assert state.maybe == [] and len(state.confirmed) == 1
    assert report["name_matches"] == 1


# The routes


async def test_the_routes_answer_only_for_the_signed_in_person(
    db_session, switched_on, monkeypatch
):
    ada, eve = await _user(db_session), await _user(db_session, "eve@example.com")
    tavily = Tavily(LINKEDIN, PODCAST)
    monkeypatch.setattr(router, "get_client", lambda: tavily.http)
    app.dependency_overrides[get_db] = lambda: db_session
    path = "/api/profile/name-search"

    def auth(user_id):
        return {"Authorization": f"Bearer {create_access_token(user_id=user_id)}"}

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get(path)).status_code == 401
            found = await client.post(path, headers=auth(ada))
            ids = [m["id"] for m in found.json()["maybe"]]
            taken = await client.post(f"{path}/decide", json={"yes": ids}, headers=auth(eve))
            await client.post(f"{path}/decide", json={"no": ids}, headers=auth(eve))
            mine = await client.get(path, headers=auth(ada))
            for _ in range(2):
                await client.post(path, headers=auth(ada))
            fourth = await client.post(path, headers=auth(ada))
    finally:
        app.dependency_overrides.clear()

    assert found.status_code == 200 and len(ids) == 2
    assert taken.json()["profile"]["linkedin_url"] is None
    assert [m["id"] for m in mine.json()["maybe"]] == ids
    assert fourth.status_code == 429
