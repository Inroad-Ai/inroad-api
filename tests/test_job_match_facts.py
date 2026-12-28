"""What a saved job says about itself, a place cut to city and country, and one
search widened on request."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.pipelines.state import ProfileSnapshot
from app.schemas.job_match import Widen
from app.schemas.sourcing import SourcingDiscoveredPosting
from app.services import match_facts, match_fit, match_widen
from app.services.match_score import MatchScore
from app.utils.places import city_and_country, city_of, home_place


def _posting(**values) -> SourcingDiscoveredPosting:
    return SourcingDiscoveredPosting(title="Backend Engineer", url="https://a.example/1", **values)


@pytest.mark.parametrize(
    ("typed", "shown", "city"),
    [
        ("House 12, DHA Phase 5, Lahore, Punjab 54000, Pakistan", "Lahore, Pakistan", "Lahore"),
        ("Berlin, Germany", "Berlin, Germany", "Berlin"),
        ("Singapore", "Singapore", "Singapore"),
        ("Pakistan", "Pakistan", None),
        (None, None, None),
    ],
)  # fmt: skip
def test_a_place_is_cut_to_city_and_country(typed, shown, city):
    assert city_and_country(typed) == shown
    assert city_of(typed) == city


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ("House 12, Street 4, DHA, Lahore, Punjab, Pakistan", "Lahore, Punjab, Pakistan"),
        ("House 12, DHA Phase 5, Lahore, Punjab 54000, Pakistan", "Lahore, Punjab, Pakistan"),
        ("221B Baker Street, London NW1 6XE, United Kingdom", "London, United Kingdom"),
        ("742 Evergreen Terrace, Springfield, Illinois, United States",
         "Springfield, Illinois, United States"),
        ("Lahore, Punjab, Pakistan", "Lahore, Punjab, Pakistan"),
        ("St Albans, United Kingdom", "St Albans, United Kingdom"),
        ("Springfield, Illinois, United States", "Springfield, Illinois, United States"),
        ("Berlin", "Berlin"),
        ("Remote", "Remote"),
        ("Pakistan", "Pakistan"),
        ("  ", None),
        (None, None),
    ],
)  # fmt: skip
def test_a_home_address_keeps_no_street(typed, kept):
    assert home_place(typed) == kept
    assert home_place(kept) == kept


def test_a_gap_left_by_the_board_is_not_shown():
    assert match_facts.place(_posting(locations=["Berlin, , Germany"])) == "Berlin, Germany"
    several = _posting(locations=["Berlin", "Munich", "berlin"])
    assert match_facts.place(several) == "Berlin, Germany and 1 more"
    assert match_facts.place(_posting(country="PK")) == "Pakistan"
    assert match_facts.place(_posting()) is None


def test_a_job_in_person_in_another_city_says_so():
    berlin = ProfileSnapshot(target_roles=["Data Scientist"], location="Berlin, Germany")

    def gap(profile=berlin, **values):
        return match_facts.facts(_posting(**values), None, profile).gap

    munich = {"locations": ["Munich, Bavaria, Germany"], "workplace_type": "onsite"}
    assert gap(**munich) == "In Munich, not Berlin"
    assert gap(**(munich | {"workplace_type": "remote"})) is None
    assert gap(**(munich | {"locations": ["Potsdam Office", "Berlin Office"]})) is None
    assert gap(**(munich | {"locations": ["Potsdam Office"]})) == "In Potsdam, not Berlin"
    assert gap(**(munich | {"locations": ["Munich, Germany", "Berlin, Germany"]})) is None
    moving = berlin.model_copy(update={"work_preference": ["relocation"]})
    assert gap(moving, **munich) is None
    assert match_facts.place(_posting(locations=["LONDON, SE1 8UG"])) == "London, United Kingdom"


@pytest.mark.parametrize(
    ("text", "pay"),
    [
        ("Pay: $120,000 - $150,000 per year plus equity", "$120,000 - $150,000 per year"),
        ("£45k to £55k", "£45k to £55k"),
        ("We place roles from £5,000 to £250,000", None),
        ("We raised $40,000,000 last year", None),
        ("A $5,000 sign-on bonus", None),
        ("Join 100-200 people", None),
        (None, None),
    ],
)
def test_only_a_stated_pay_range_is_shown(text, pay):
    assert match_facts.salary(text) == pay


def test_remote_said_in_the_place_is_the_workplace():
    facts = match_facts.facts(
        _posting(locations=["APAC or China (Remote)"]), None, ProfileSnapshot(target_roles=["X"])
    )
    assert (facts.place, facts.workplace) == ("APAC or China", "remote")
    assert match_facts.place(_posting(locations=["Worldwide – Remote"])) == "Worldwide"
    assert match_facts.place(_posting(locations=["Remote"])) == "Remote"


def test_a_title_for_one_country_is_not_open_to_another():
    def fits(title: str) -> bool:
        posting = SourcingDiscoveredPosting(
            title=title,
            url="https://a.example/1",
            locations=["APAC or China (Remote)"],
            workplace_type="remote",
        )
        return match_fit._open_to(posting, set(), "PK")

    assert fits("Full Stack Engineer") is True
    assert fits("Full Stack Engineer (Pakistan)") is True
    assert fits("Full Stack Engineer (China)") is False
    assert fits("Full Stack Engineer (contract)") is True


def test_the_gap_names_what_is_missing():
    def score(missing):
        return MatchScore(score=70, band="good", parts=(), matched=(), missing=missing)

    assert match_facts.gap(score(("Kafka",))) == "Asks for Kafka, which is not on your profile"
    three = match_facts.gap(score(("Kafka", "Go", "Rust")))
    assert three == "Asks for Kafka, Go and 1 more, which are not on your profile"
    assert match_facts.gap(score(())) is None


def test_only_a_wider_search_that_would_have_kept_something_is_offered():
    berlin = ProfileSnapshot(target_roles=["Backend Engineer"], work_preference=["onsite"])
    left_out = {"fit.location": 3, f"fit.{match_widen.OLD_REASON}": 7}

    offered = match_widen.options(berlin, left_out, [])
    assert [(o["key"], o["count"]) for o in offered] == [("remote", 3), ("older", 7)]
    assert [o["key"] for o in match_widen.options(berlin, left_out, [Widen.older])] == ["remote"]
    assert match_widen.options(berlin, {}, []) == []
    remote = berlin.model_copy(update={"work_preference": ["Remote"]})
    assert [o["key"] for o in match_widen.options(remote, left_out, [])] == ["older"]
    nurse = berlin.model_copy(update={"target_roles": ["Registered Nurse"]})
    assert [o["key"] for o in match_widen.options(nurse, left_out, [])] == ["older"]


def test_widening_changes_the_search_and_not_the_profile():
    profile = ProfileSnapshot(target_roles=["Backend Engineer"], work_preference=["onsite"])
    assert match_widen.profile_for(profile, [Widen.remote]).work_preference == ["onsite", "remote"]
    assert profile.work_preference == ["onsite"]
    assert match_widen.max_age([Widen.older]) == timedelta(days=180)
    assert match_widen.max_age([]) == timedelta(days=90)
    assert match_widen.asked({"widen": ["older", "later version"]}) == [Widen.older]
    assert match_widen.asked(None) == []
