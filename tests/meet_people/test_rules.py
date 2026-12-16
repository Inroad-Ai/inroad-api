"""The code-only parts: the intent's new fields, repeats, the per-org cap,
the checked why, code scoring, team page titles, and the HTTP routes."""

from __future__ import annotations

from collections import Counter
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.rate_limit_policies import MEET_PEOPLE_RUN_PER_USER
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
    assert MEET_PEOPLE_RUN_PER_USER.limit == 3
    assert MEET_PEOPLE_RUN_PER_USER.window_seconds == 24 * 3600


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

    kept = await gates.gate(people, known={}, is_blocked=never, removed=removed)

    assert len(kept) == 3 and removed == {"too_many_from_org": 1}


def test_a_why_must_name_something_from_the_quote():
    person = candidate()

    assert scoring.checked_why("Leads payments product.", person) == "Leads payments product."
    assert scoring.checked_why("Ayesha Khan is great.", person) == person.sources[0].quote
    assert scoring.checked_why("", person) == person.sources[0].quote


def test_code_scoring_counts_roles_and_topics():
    plan = SourcingPlan(roles=["Product Manager"], topics=["payments"])

    assert scoring.code_fit(candidate(), plan) == 70
    assert scoring.code_fit(candidate(title="Engineer", quote="Ayesha Khan codes."), plan) == 40


def test_team_page_titles_must_fit_a_role():
    assert title_fits("Senior Product Managers", ["Product Manager"])
    assert not title_fits("Accountant", ["Product Manager", "PM"])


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
    assert client.get(f"/api/goals/{goal}/meet-people/search/latest").status_code == 401
