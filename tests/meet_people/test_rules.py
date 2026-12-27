"""The code-only parts: the intent's new fields, repeats, the per-org cap,
the checked why, code scoring, team page titles, and the HTTP routes."""

from __future__ import annotations

from collections import Counter
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.rate_limit_policies import MEET_PEOPLE_RUN_PER_USER
from app.core.settings import Settings, settings
from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.journeys.registry import job_for
from app.main import app
from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.schemas.sourcing import SourcingPersonSource, SourcingPlan
from app.pipelines.meet_people.services import gates, people_search, scoring
from app.pipelines.meet_people.services.team_pages import title_fits


def candidate(name="Ayesha Khan", org="Payfast", domain="payfast.pk", **extra) -> Candidate:
    quote = extra.pop("quote", f"{name} leads payments product at {org}.")
    return Candidate(
        name=name,
        title=extra.pop("title", "Product Manager"),
        org=org,
        org_domain=domain,
        sources=[
            SourcingPersonSource(url=f"https://lu.ma/{uuid4().hex[:6]}", kind="event", quote=quote)
        ],
        found_by=["event"],
        **extra,
    )


def test_where_and_leave_out_are_cleaned_and_bounded():
    intent = MeetPeopleIntent(
        who="PMs", where=[" Karachi ", "", "karachi", "Lahore"], leave_out=["x"]
    )

    assert intent.where == ["Karachi", "Lahore"]
    with pytest.raises(ValidationError):
        MeetPeopleIntent(who="PMs", where=[f"c{n}" for n in range(6)])
    with pytest.raises(ValidationError):
        MeetPeopleIntent(who="PMs", unknown=True)


def test_the_run_kind_belongs_to_meet_people():
    assert job_for("meet_people", "meet_people_find") == "find_people_job"
    assert job_for("job_seeker", "meet_people_find") is None
    assert MEET_PEOPLE_RUN_PER_USER.limit == settings.meet_people_runs_per_day
    assert MEET_PEOPLE_RUN_PER_USER.window_seconds == 24 * 3600


def test_a_person_gets_fifty_searches_a_day_unless_the_server_says_otherwise():
    assert Settings.model_fields["meet_people_runs_per_day"].default == 50


def test_repeats_merge_by_name_and_org_domain_or_profile():
    removed: Counter[str] = Counter()
    a = candidate()
    b = candidate(name="ayesha  KHAN", org="Payfast Ltd")
    c = candidate(org=None, domain=None, links={"linkedin": "https://linkedin.com/in/ak"})
    d = candidate(org="Other", domain="other.io", links={"linkedin": "https://linkedin.com/in/ak"})

    kept = gates.dedupe([a, b, c, d], removed)

    assert len(kept) == 2 and removed["duplicate"] == 2
    assert len(kept[0].sources) == 2


async def test_at_most_three_per_org():
    removed: Counter[str] = Counter()

    async def never(email, domain):
        return False

    people = [candidate(name=n) for n in ("Ann One", "Ben Two", "Cat Three", "Dan Four")]

    kept = await gates.gate(people, known=[], is_blocked=never, removed=removed)

    assert len(kept) == 3 and removed == {"too_many_from_org": 1}


async def test_only_turned_down_and_contacted_people_are_gated_out():
    removed: Counter[str] = Counter()

    async def never(email, domain):
        return False

    people = [candidate(name=n, org=n, domain=None) for n in ("Ann One", "Ben Two", "Cat Three")]
    known = [
        gates.Known("Ann One", "dismissed"),
        gates.Known("Ben Two", "contacted"),
        gates.Known("Cat Three", "saved"),
    ]

    kept = await gates.gate(people, known=known, is_blocked=never, removed=removed)

    assert [p.name for p in kept] == ["Cat Three"]
    assert removed == {"dismissed": 1, "already_saved": 1}


def test_a_why_must_name_something_from_the_quote():
    person = candidate()

    assert scoring.checked_why("Leads payments product.", person) == "Leads payments product."
    assert scoring.checked_why("Ayesha Khan is great.", person) == person.sources[0].quote
    assert scoring.checked_why("", person) == person.sources[0].quote


def test_code_checks_give_the_same_points_as_the_model():
    plan = SourcingPlan(roles=["Product Manager"], topics=["payments"], places=["Karachi"])
    intent = MeetPeopleIntent(who="Product managers", where=["Karachi"])

    # Role match 50, field "payments" in the quote 25, place not stated 8.
    assert scoring.code_fit(candidate(), intent, plan) == 83
    engineer = candidate(title="Engineer", quote="Ayesha Khan codes.", place="Karachi")
    # Role near (sourcing let the title through) 25, field unknown 8, place 25.
    assert scoring.code_fit(engineer, intent, plan) == 58


@pytest.mark.parametrize(
    ("title", "role", "fits"),
    [
        ("Head of Product", "Product Manager", True),
        ("Marketing Manager", "Product Manager", False),
        ("Founder & CEO", "Founder", True),
        ("CTO", "Software Engineer", False),
        ("Senior Product Managers", "Product Manager", True),
        ("Co-founder & CEO", "Startup Founder", True),
        ("Accountant", "PM", False),
    ],
)
def test_team_page_titles_use_sourcings_rule(title, role, fits):
    assert title_fits(title, [role]) is fits


def test_only_a_work_domain_is_skipped():
    assert people_search.own_domain("me@acme.io") == "acme.io"
    assert people_search.own_domain("me@gmail.com") is None
    assert people_search.own_domain(None) is None


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_the_routes_need_a_token(client):
    goal = uuid4()
    assert client.post(f"/api/goals/{goal}/meet-people/search").status_code == 401
    assert client.post(f"/api/goals/{goal}/meet-people/search?find_more=true").status_code == 401
    assert client.get(f"/api/goals/{goal}/meet-people/search/latest").status_code == 401
    assert client.get(f"/api/goals/{goal}/meet-people/people").status_code == 401


@pytest.mark.parametrize(
    ("title", "role", "fits"),
    [
        ("Executive Headteacher", "Head Teacher", True),
        ("Head Teacher", "Headteacher", True),
        ("Co-founder and CEO", "Cofounder", True),
        ("Teacher", "Head Teacher", False),
    ],
)
def test_a_title_written_as_one_word_or_two_is_the_same_job(title, role, fits):
    assert title_fits(title, [role]) is fits
