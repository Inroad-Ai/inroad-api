"""Scoring the reason for meeting, and namesakes at another organization."""

from __future__ import annotations

from collections import Counter

import pytest

from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.schemas.sourcing import SourcingPersonSource, SourcingPlan
from app.pipelines.meet_people.services import gates, scoring
from app.pipelines.meet_people.services.gates import Known
from tests.meet_people.fakes import FakeModel

pytestmark = pytest.mark.asyncio

INTENT = MeetPeopleIntent(
    who="Climate tech founders", why="Learn how they use air quality sensors", where=["Karachi"]
)


def candidate(name: str, quote: str, **values) -> Candidate:
    return Candidate(
        name=name,
        sources=[SourcingPersonSource(url="https://example.com/p", kind="article", quote=quote)],
        **values,
    )


async def test_the_reason_is_a_check_only_when_one_is_given():
    assert "subject" in scoring.criteria(INTENT, None)
    assert "subject" not in scoring.criteria(MeetPeopleIntent(who="Founders"), None)


async def test_code_matches_the_reason_from_the_persons_words():
    omar = candidate("Omar Ali", "Omar Ali builds air quality sensors.", title="Founder")
    hira = candidate("Hira Shah", "Hira Shah sells solar roofs.", title="Founder")

    near = scoring.code_checks(omar, INTENT, None)["subject"]
    far = scoring.code_checks(hira, INTENT, None)["subject"]

    assert near.result == "match" and "sensors" in near.evidence
    assert far.result == "unknown" and far.evidence == scoring.NOT_STATED
    assert scoring.code_fit(omar, INTENT, None) > scoring.code_fit(hira, INTENT, None)


async def test_the_reason_adds_thirty_points_of_the_sum():
    checks = {
        "role": scoring.Check(result="match", evidence="Founder"),
        "place": scoring.Check(result="match", evidence="Karachi"),
        "subject": scoring.Check(result="unknown"),
    }

    fit, breakdown = scoring.fit_from(checks, ["role", "place", "subject"])

    assert fit == round(83 * 100 / 105)
    assert breakdown[-1].criterion == "subject"


async def test_the_reason_never_makes_up_for_the_wrong_role():
    model = FakeModel()
    model.checks = {"Omar Ali": {"role": "no"}}
    omar = candidate("Omar Ali", "Omar Ali tests air quality sensors.", place="Karachi")
    sara = candidate("Sara Malik", "Sara Malik builds air quality sensors.", place="Karachi")
    plan = SourcingPlan(topics=["air quality"])
    removed: Counter[str] = Counter()

    kept = await scoring.score(model, INTENT, [omar, sara], plan, removed, [])

    assert omar.fit >= scoring.MIN_FIT
    assert [p.name for p in kept] == ["Sara Malik"] and removed["low_fit"] == 1


async def test_the_models_reason_needs_evidence_from_the_persons_data():
    person = candidate("Omar Ali", "Omar Ali builds air monitors.", title="Founder")

    kept = scoring.checked(scoring.Check(result="match", evidence="air monitors"), person)
    made_up = scoring.checked(scoring.Check(result="match", evidence="won a Nobel prize"), person)

    assert kept.result == "match"
    assert made_up.result == "unknown"


async def test_the_prompt_asks_about_the_reason():
    text = scoring.prompt(INTENT, [candidate("Omar Ali", "Omar Ali.")], None)
    assert '"subject": {...},' in text
    assert '"subject"' not in scoring.prompt(
        MeetPeopleIntent(who="Founders"), [candidate("Omar Ali", "Omar Ali.")], None
    )


async def _never(email, domain) -> bool:
    return False


async def _gate(person: Candidate, *known: Known) -> tuple[list[Candidate], Counter]:
    removed: Counter[str] = Counter()
    kept = await gates.gate([person], known=list(known), is_blocked=_never, removed=removed)
    return kept, removed


@pytest.mark.parametrize("status", ["dismissed", "contacted"])
async def test_a_namesake_at_another_organization_stays(status):
    known = Known(name="Ali Khan", status=status, org="Acme", domain="acme.io")
    other = candidate("Ali Khan", "Ali Khan.", org="GreenCo", org_domain="greenco.com")

    kept, removed = await _gate(other, known)

    assert kept and not removed


@pytest.mark.parametrize(
    ("org", "domain"),
    [
        ("Acme", "acme.io"),
        ("Acme Inc.", None),
        ("Acme Robotics", "acme.io"),
        (None, None),
    ],
)
async def test_the_same_person_or_one_we_cannot_tell_apart_is_removed(org, domain):
    known = Known(name="Ali Khan", status="dismissed", org="Acme", domain="acme.io")
    again = candidate("ali  khan", "Ali Khan.", org=org, org_domain=domain)

    kept, removed = await _gate(again, known)

    assert not kept and removed["dismissed"] == 1
