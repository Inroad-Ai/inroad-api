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
        ("Salary: from £32,000 plus benefits", "From £32,000"),
        ("Salary from £32,000 per annum.", "From £32,000 per annum"),
        ("Pay: £32,000+", "From £32,000"),
        ("Salary up to €60k", "Up to €60k"),
        ("The salary is £45,000", "£45,000"),
        ("Salary: PKR 150,000 per month", "PKR 150,000 per month"),
        ("Compensation: £500,000,000 fund", None),
        ("Salary: £5,000 bonus", None),
        ("Salary: £40 million payroll", None),
        ("Our customers pay from £50,000 a year", None),
        ("Salary from £5,000 to £250,000", None),
        ("From £32,000 raised for charity", None),
    ],
)
def test_only_stated_pay_is_shown(text, pay):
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


@pytest.mark.parametrize(
    ("text", "days"),
    [
        ("Hybrid, with 3 office days a week", "3 days a week in the office"),
        ("You will spend 3 days a week in the office.", "3 days a week in the office"),
        ("two to three days per week in our London office", "2 to 3 days a week in the office"),
        ("In the office at least 2 days a week", "2 days a week in the office"),
        ("one day a week on-site", "1 day a week in the office"),
        ("3 days a week from home", None),
        ("Your first 3 days in the office are onboarding", None),
        ("In the office or 3 days a week from home", None),
        ("2 days a month in the office", None),
        (None, None),
    ],
)
def test_office_days_are_read_only_when_a_week_is_named(text, days):
    assert match_facts.office_days(text) == days


def test_another_city_is_said_even_when_the_posting_gives_no_workplace():
    manchester = ProfileSnapshot(target_roles=["Data Analyst"], location="Manchester, UK")

    def seen(*locations, **values):
        return match_facts.facts(_posting(locations=list(locations), **values), None, manchester)

    coventry = seen("Coventry, England, United Kingdom")
    assert (coventry.gap, coventry.other_city) == ("In Coventry, not Manchester", True)
    assert seen("Ellesmere Port, England, United Kingdom").other_city
    assert seen("London").other_city
    for near_or_unclear in (
        "Manchester, England",
        "Salford, Greater Manchester, UK",
        "Salford, UK",
        "Stockport, United Kingdom",
        "United Kingdom",
        "EMEA",
        "Worldwide",
        "Multiple Locations, United Kingdom",
        "Home based, Leeds, UK",
    ):
        assert not seen(near_or_unclear).other_city, near_or_unclear
    assert not seen("Coventry, UK", workplace_type="remote").other_city
    assert not seen().other_city


@pytest.mark.parametrize(
    ("location", "gap", "place"),
    [
        ("Hybrid - Leeds", "In Leeds, not Manchester", "Leeds"),
        ("Leeds (On-site)", "In Leeds, not Manchester", "Leeds"),
        ("Warrington, Cheshire", "In Warrington, not Manchester", "Warrington"),
        ("Multiple Locations, United Kingdom", None, "Multiple Locations, United Kingdom"),
        ("EMEA", None, "EMEA"),
        ("Stockport, UK", None, "Stockport, United Kingdom"),
    ],
)
def test_only_a_real_city_is_said_to_be_another_one(location, gap, place):
    manchester = ProfileSnapshot(target_roles=["Data Analyst"], location="Manchester, UK")
    posting = _posting(locations=[location], workplace_type="hybrid")
    seen = match_facts.facts(posting, None, manchester)
    assert (seen.gap, seen.other_city, seen.place) == (gap, gap is not None, place)


def test_a_worldwide_remote_job_is_not_placed_in_the_city_it_is_filed_under():
    posting = SourcingDiscoveredPosting(
        title="Frontend Developer (100% Remote Worldwide)",
        url="https://a.example/1",
        locations=["Rome, Malta"],
    )
    seen = match_facts.facts(posting, None, ProfileSnapshot(target_roles=["X"], location="Lahore"))
    assert (seen.place, seen.workplace, seen.other_city) == ("Worldwide", "remote", False)
