"""Profile chips: the pure builder, the service over a real profile row, and the
routes. Upstreams are scripted; every person and company is synthetic."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.db import profiles as profiles_db
from app.schemas.discover import ChipOut, ChipsOut, DiscoverQueryOut, DiscoverQueryResultsOut
from app.services import discover_queries as svc
from app.services import intelligence_client as ic
from app.services import profile_chips as pc
from app.services import sourcing_client as sc
from tests.helpers import make_user

CATALOG = [
    DiscoverQueryOut(
        slug=f"card-{i}",
        label=f"Card {i}",
        category="signal" if i % 2 else "role",
        filters={"days": 7},
    )
    for i in range(10)
]

FULL = pc.ChipInput(
    target_roles=["backend engineer", "Data Scientist"],
    skills=["Python", "Django", "PostgreSQL"],
    location="London, UK",
    work_preference=["remote", "relocation"],
    regions=["europe", "uk"],
)


def labels(chips: list[ChipOut]) -> list[str]:
    return [c.label for c in chips]


# --- builder: each field on its own ---


def test_a_role_makes_a_best_chip_with_a_role_filter():
    (chip,) = pc.personalized_chips(pc.ChipInput(target_roles=["backend engineer"]))
    assert chip.label == "Backend Engineer roles"
    assert chip.filters == {"role_keyword": "backend engineer"}
    assert (chip.kind, chip.relevance, chip.reason) == ("role", "best", "Your target role")


def test_a_role_that_already_has_capitals_is_kept_as_typed():
    (chip,) = pc.personalized_chips(pc.ChipInput(target_roles=["iOS Developer"]))
    assert chip.label == "iOS Developer roles"


def test_a_known_city_adds_its_country():
    (chip,) = pc.personalized_chips(pc.ChipInput(location="London, UK"))
    assert chip.label == "Jobs in London"
    assert chip.filters == {"city": "london", "country": "GB"}
    assert (chip.kind, chip.relevance) == ("location", "best")


def test_an_unknown_city_is_city_only():
    (chip,) = pc.personalized_chips(pc.ChipInput(location="Smallville"))
    assert chip.filters == {"city": "smallville"}


@pytest.mark.parametrize("location", [None, "", "   ", ", UK", "x" * 61])
def test_a_missing_or_unusable_location_makes_no_chip(location):
    assert pc.personalized_chips(pc.ChipInput(location=location)) == []


def test_remote_makes_a_good_workplace_chip_and_other_modes_make_none():
    (chip,) = pc.personalized_chips(pc.ChipInput(work_preference=["remote"]))
    assert chip.filters == {"workplace": "remote"}
    assert chip.relevance == "good"
    assert pc.personalized_chips(pc.ChipInput(work_preference=["hybrid", "onsite"])) == []


def test_a_region_filters_by_its_countries():
    (chip,) = pc.personalized_chips(pc.ChipInput(regions=["uk"]))
    assert chip.label == "Opportunities in the UK"
    assert chip.filters == {"country": ["GB"]}
    assert (chip.kind, chip.relevance) == ("region", "good")


def test_europe_lists_many_countries_and_sorted():
    (chip,) = pc.personalized_chips(pc.ChipInput(regions=["europe"]))
    countries = chip.filters["country"]
    assert isinstance(countries, list) and countries == sorted(countries)
    assert {"DE", "FR", "GB"} <= set(countries)


def test_a_skill_makes_a_good_keywords_chip():
    (chip,) = pc.personalized_chips(pc.ChipInput(skills=["Python"]))
    assert chip.label == "Python opportunities"
    assert chip.filters == {"keywords": "python"}
    assert (chip.kind, chip.relevance, chip.reason) == ("skill", "good", "Your skill")


# --- builder: a full profile ---


def test_a_full_profile_orders_best_then_good_and_has_no_repeats():
    chips = pc.personalized_chips(FULL)
    assert [c.relevance for c in chips] == sorted(
        (c.relevance for c in chips), key=lambda r: {"best": 0, "good": 1, "explore": 2}[r]
    )
    assert labels(chips)[:3] == ["Backend Engineer roles", "Data Scientist roles", "Jobs in London"]
    assert len({c.slug for c in chips}) == len(chips)
    assert len(chips) == 9


def test_every_filter_is_one_intelligence_accepts():
    allowed = {"role_keyword", "city", "country", "workplace", "keywords"}
    for chip in pc.personalized_chips(FULL):
        assert set(chip.filters) <= allowed


def test_duplicate_and_blank_entries_are_dropped():
    data = pc.ChipInput(target_roles=["Backend", "backend", " "], skills=["Go", "go"])
    chips = pc.personalized_chips(data)
    assert labels(chips) == ["Backend roles", "Go opportunities"]


def test_the_list_never_exceeds_the_cap():
    many = pc.ChipInput(
        target_roles=[f"role{i}" for i in range(50)], skills=[f"s{i}" for i in range(50)]
    )
    assert len(pc.personalized_chips(many)) <= pc.MAX_CHIPS


def test_slugs_are_stable_and_valid_for_the_results_route():
    first = pc.personalized_chips(FULL)
    second = pc.personalized_chips(FULL)
    assert [c.slug for c in first] == [c.slug for c in second]
    for chip in first:
        assert chip.slug.startswith(pc.PROFILE_PREFIX)
        assert len(chip.slug) <= 80 and chip.slug == chip.slug.lower()


# --- builder: Anywhere ---


def test_anywhere_makes_no_region_chip_of_its_own_and_adds_explore_regions():
    chips = pc.personalized_chips(pc.ChipInput(target_roles=["Backend"], regions=["worldwide"]))
    assert chips[0].label == "Backend roles"
    explore = [c for c in chips if c.relevance == "explore"]
    assert labels(explore) == [
        "Opportunities in Europe",
        "Opportunities in the US",
        "Opportunities in the UK",
        "Opportunities in the Middle East",
    ]
    assert all(c.kind == "region" and c.reason == "Worth exploring" for c in explore)
    assert chips[-4:] == explore


def test_anywhere_with_no_roles_or_skills_gets_more_explore_chips():
    chips = pc.personalized_chips(pc.ChipInput(regions=["worldwide"]))
    assert len(chips) == pc.EXPLORE_MAX_NO_SKILLS


def test_anywhere_never_shows_a_worldwide_region_chip():
    chips = pc.personalized_chips(pc.ChipInput(regions=["worldwide"]))
    assert not any("worldwide" in c.label.lower() for c in chips)


def test_anywhere_ignores_other_regions_if_both_are_stored():
    chips = pc.personalized_chips(pc.ChipInput(skills=["Go"], regions=["worldwide", "canada"]))
    assert not any(c.reason == "Your region" for c in chips)


def test_explore_chips_come_after_every_personal_chip():
    data = pc.ChipInput(
        target_roles=["Backend"], skills=["Go"], location="Dubai", regions=["worldwide"]
    )
    chips = pc.personalized_chips(data)
    seen_explore = False
    for chip in chips:
        seen_explore = seen_explore or chip.relevance == "explore"
        assert not (seen_explore and chip.relevance != "explore")


# --- builder: completeness and starters ---


def test_a_full_profile_is_complete_with_nothing_missing_and_no_starters():
    out = pc.build_chips(FULL, CATALOG)
    assert out.complete is True and out.missing_fields == []
    assert all(c.kind != "starter" for c in out.chips)


def test_an_empty_profile_gets_starters_and_every_field_is_missing():
    out = pc.build_chips(pc.ChipInput(), CATALOG)
    assert out.complete is False
    assert out.missing_fields == [
        "target_roles",
        "skills",
        "location",
        "work_preference",
        "regions",
    ]
    assert len(out.chips) == pc.STARTER_FLOOR
    assert all(c.kind == "starter" for c in out.chips)


def test_starters_put_signal_cards_first_and_keep_their_catalog_slug():
    out = pc.build_chips(pc.ChipInput(), CATALOG)
    assert out.chips[0].category == "signal"
    assert out.chips[0].slug.startswith("card-")


def test_a_thin_profile_keeps_its_own_chips_first_then_fills_to_the_floor():
    out = pc.build_chips(pc.ChipInput(target_roles=["Backend"]), CATALOG)
    assert out.complete is False
    assert out.chips[0].kind == "role"
    assert len(out.chips) == pc.STARTER_FLOOR
    assert out.missing_fields == ["skills", "location", "work_preference", "regions"]


def test_three_personal_chips_is_enough_to_be_complete():
    data = pc.ChipInput(target_roles=["A", "B", "C"])
    assert pc.build_chips(data, CATALOG).complete is True


def test_an_empty_profile_with_no_catalog_is_empty_but_incomplete():
    out = pc.build_chips(pc.ChipInput(), [])
    assert out.chips == [] and out.complete is False


def test_the_chip_list_is_never_empty_for_any_mix_of_filled_fields_with_a_catalog():
    fields = [
        {"target_roles": ["Backend"]},
        {"skills": ["Go"]},
        {"location": "Berlin"},
        {"work_preference": ["remote"]},
        {"regions": ["uk"]},
        {"regions": ["worldwide"]},
        {"location": "???", "work_preference": ["onsite"]},
    ]
    for mask in range(2 ** len(fields)):
        merged: dict[str, Any] = {}
        for i, part in enumerate(fields):
            if mask >> i & 1:
                merged |= part
        assert pc.build_chips(pc.ChipInput(**merged), CATALOG).chips, merged


def test_chip_input_reads_a_profile_row_and_tolerates_junk():
    row = SimpleNamespace(
        target_roles=["Backend", 5, None],
        resume_parsed_json={"skills": ["Go", {"x": 1}, "  Rust  "]},
        location=" Berlin ",
        work_preference=["remote"],
        regions=["uk"],
    )
    data = pc.chip_input(row)
    assert data.target_roles == ["Backend"]
    assert data.skills == ["Go", "Rust"]
    assert data.location == "Berlin"


def test_chip_input_for_no_profile_or_no_resume():
    assert pc.chip_input(None) == pc.ChipInput()
    row = SimpleNamespace(
        target_roles=[], resume_parsed_json=None, location=None, work_preference=[], regions=[]
    )
    assert pc.chip_input(row) == pc.ChipInput()


# --- service over a real profile row ---


def sourcing_factory(down: bool = False):
    def handle(request: httpx.Request) -> httpx.Response:
        if down:
            return httpx.Response(503, json={})
        return httpx.Response(200, json=[c.model_dump() for c in CATALOG])

    async def tokens(*, audience: str, scope: str) -> str:
        return scope

    async def no_sleep(_: float) -> None:
        return None

    return lambda: sc.SourcingClient(
        "http://sourcing.test",
        tokens,
        http=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        sleep=no_sleep,
        max_attempts=1,
    )


async def make_profile(db_session, email: str, **values: Any) -> UUID:
    user_id = await make_user(db_session, email)
    base = {
        "first_name": "Test",
        "last_name": "User",
        "email": email,
        "phone": "+440000000",
    }
    await profiles_db.upsert_profile(db_session, user_id=user_id, values={**base, **values})
    return user_id


async def test_a_full_profile_gets_personal_chips_and_no_catalog_call(db_session):
    user = await make_profile(
        db_session,
        "full@chips.test",
        target_roles=["Backend Engineer"],
        work_preference=["remote"],
        location="London",
        regions=["uk"],
        resume_parsed_json={"skills": ["Python", "Django"]},
    )

    def must_not_be_called():
        raise AssertionError("catalog read for a complete profile")

    out = await svc.list_chips(db_session, user, sourcing_factory=must_not_be_called)
    assert out.complete is True
    assert labels(out.chips)[0] == "Backend Engineer roles"
    assert "Python opportunities" in labels(out.chips)


async def test_a_user_with_no_profile_gets_starters_and_a_complete_your_profile_signal(db_session):
    user = await make_user(db_session, "none@chips.test")
    out = await svc.list_chips(db_session, user, sourcing_factory=sourcing_factory())
    assert out.complete is False
    assert len(out.chips) == pc.STARTER_FLOOR
    assert "target_roles" in out.missing_fields


async def test_a_thin_profile_still_gets_its_own_chips_when_sourcing_is_down(db_session):
    user = await make_profile(db_session, "thin@chips.test", target_roles=["Backend"])
    out = await svc.list_chips(db_session, user, sourcing_factory=sourcing_factory(down=True))
    assert labels(out.chips) == ["Backend roles"]
    assert out.complete is False


async def test_users_get_their_own_chips_not_each_others(db_session):
    a = await make_profile(db_session, "a@chips.test", target_roles=["Backend"])
    b = await make_profile(db_session, "b@chips.test", target_roles=["Designer"])
    out_a = await svc.list_chips(db_session, a, sourcing_factory=sourcing_factory(down=True))
    out_b = await svc.list_chips(db_session, b, sourcing_factory=sourcing_factory(down=True))
    assert labels(out_a.chips) == ["Backend roles"]
    assert labels(out_b.chips) == ["Designer roles"]


async def test_a_chip_slug_resolves_only_for_its_owner(db_session):
    a = await make_profile(db_session, "own@chips.test", target_roles=["Backend"])
    b = await make_profile(db_session, "other@chips.test", target_roles=["Designer"])
    slug = pc.personalized_chips(pc.ChipInput(target_roles=["Backend"]))[0].slug
    assert await svc.profile_chip_filters(db_session, a, slug) == {"role_keyword": "backend"}
    assert await svc.profile_chip_filters(db_session, b, slug) is None
    assert await svc.profile_chip_filters(db_session, a, "p-unknown") is None


async def test_running_a_profile_chip_sends_its_filters_and_skips_the_catalog():
    seen: list[dict[str, Any]] = []
    sourcing_paths: list[str] = []

    def intelligence(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "personalized": True,
                "applied_filters": {"role_keyword": "backend"},
                "ignored_filters": [],
                "matched": 0,
                "truncated": False,
                "items": [],
            },
        )

    async def tokens(*, audience: str, scope: str) -> str:
        return scope

    def sourcing(request: httpx.Request) -> httpx.Response:
        sourcing_paths.append(request.url.path)
        return httpx.Response(200, json={"items": []})

    def sourcing_client() -> sc.SourcingClient:
        return sc.SourcingClient(
            "http://sourcing.test",
            tokens,
            http=httpx.AsyncClient(transport=httpx.MockTransport(sourcing)),
            max_attempts=1,
        )

    user = uuid4()
    out = await svc.run_query(
        user,
        "p-abc",
        filters={"role_keyword": "backend"},
        sourcing_factory=sourcing_client,
        intelligence_factory=lambda: ic.IntelligenceClient(
            "http://intelligence.test",
            tokens,
            http=httpx.AsyncClient(transport=httpx.MockTransport(intelligence)),
        ),
    )
    assert out.matched == 0
    assert sourcing_paths == ["/v1/opportunities/search"]
    assert seen == [{"user_id": str(user), "filters": {"role_keyword": "backend"}, "limit": 40}]


# --- routes ---


def auth(user_id: UUID) -> dict[str, str]:
    token = create_access_token(user_id)
    return {"Authorization": "Bearer " + token}


@pytest.fixture
def client(monkeypatch):
    from app.main import app

    stored: dict[str, Any] = {}

    async def list_chips(db, user_id, **_):
        stored["list_user"] = user_id
        return ChipsOut(chips=pc.personalized_chips(FULL), complete=True, missing_fields=[])

    async def chip_filters(db, user_id, slug):
        stored["slug"] = slug
        return {"role_keyword": "backend"} if slug == "p-mine" else None

    async def profile_for(db, user_id):
        return None

    async def run_query(user_id, slug, limit=None, *, profile=None, filters=None, **_):
        stored["filters"] = filters
        return DiscoverQueryResultsOut(
            personalized=False,
            applied_filters=filters or {},
            ignored_filters=[],
            matched=0,
            truncated=False,
            items=[],
        )

    monkeypatch.setattr(svc, "list_chips", list_chips)
    monkeypatch.setattr(svc, "profile_chip_filters", chip_filters)
    monkeypatch.setattr(svc, "profile_for", profile_for)
    monkeypatch.setattr(svc, "run_query", run_query)
    with TestClient(app) as test_client:
        test_client.stored = stored
        yield test_client


def test_the_chips_route_needs_a_signed_in_user(client):
    assert client.get("/api/discover/chips").status_code == 401


def test_the_chips_route_returns_chips_with_reason_and_relevance(client):
    user = uuid4()
    response = client.get("/api/discover/chips", headers=auth(user))
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"chips", "complete", "missing_fields"}
    assert body["complete"] is True
    assert set(body["chips"][0]) == {
        "slug",
        "label",
        "category",
        "filters",
        "kind",
        "reason",
        "relevance",
    }
    assert client.stored["list_user"] == user


def test_an_unknown_profile_chip_is_a_404_and_nothing_is_ranked(client):
    response = client.post(
        "/api/discover/query-results", json={"slug": "p-nope"}, headers=auth(uuid4())
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "query_not_found"
    assert "filters" not in client.stored


def test_the_old_queries_route_is_unchanged(client):
    assert client.get("/api/discover/queries").status_code == 401


def test_a_known_profile_chip_runs_with_its_own_filters(client):
    response = client.post(
        "/api/discover/query-results", json={"slug": "p-mine"}, headers=auth(uuid4())
    )
    assert response.status_code == 200
    assert client.stored["filters"] == {"role_keyword": "backend"}


def test_a_catalog_slug_still_goes_to_sourcing_with_no_override(client):
    client.post(
        "/api/discover/query-results", json={"slug": "recently-funded"}, headers=auth(uuid4())
    )
    assert client.stored["filters"] is None
    assert "slug" not in client.stored
