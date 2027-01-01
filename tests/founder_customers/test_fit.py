"""The fit rating and the founder's checks: rules only, and saving the checks."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.journeys.founder import routes_fit
from app.journeys.founder import service as founder_service
from app.pipelines.founder_customers.schemas.fit import FounderCheck, FounderChecksIn
from app.pipelines.founder_customers.schemas.founder import Customer, CustomerType
from app.pipelines.founder_customers.services import fit
from tests.founder_customers.test_outreach import (
    CUSTOMER,
    _finished_run,
    _founder,
    queue,  # noqa: F401 - fixture
    site,  # noqa: F401 - fixture
)
from tests.helpers import make_user

TODAY = date(2026, 12, 28)
TYPES = [
    CustomerType(
        id="devops-teams",
        kind="company",
        name="DevOps teams",
        description="Teams that run servers",
        signals=["Hiring DevOps engineers"],
    )
]


def customer(**over) -> Customer:
    return Customer.model_validate(
        {
            "kind": "company",
            "name": "Acme",
            "customer_type": "devops-teams",
            "why": "Hiring DevOps engineers",
            "rank": 1,
            "proof": [
                {"quote": "We are hiring DevOps engineers", "url": "u", "date": "2026-12-01"},
                {"quote": "We moved to Zendesk", "url": "u"},
            ],
            "contact": {
                "route": "email",
                "person": {"name": "Sam Lee", "source_url": "u", "own_site": True},
                "email": {"value": "sam@acme.example", "status": "verified"},
            },
            **over,
        }
    )


def rated(one: Customer, checks=None, works_with=("Zendesk",)) -> Customer:
    checks = fit.default_checks(list(works_with)) if checks is None else checks
    return fit.annotate([one], checks, types=TYPES, works_with=list(works_with), today=TODAY)[0]


def answers(one: Customer) -> dict[str, str]:
    return {result.id: result.result for result in one.checks}


def test_a_well_shown_company_is_strong_and_passes_every_check():
    one = rated(customer())
    assert one.fit.rating == "strong"
    assert set(answers(one).values()) == {"pass"}
    assert len(one.checks) == 5


def test_a_contact_never_makes_a_good_match():
    """Nothing it said shows a need, so a named person and a checked email change nothing."""
    quiet = {
        "why": "Makes chairs",
        "proof": [
            {"quote": "We make chairs", "url": "u", "date": "2026-12-01"},
            {"quote": "Our chairs last", "url": "u"},
        ],
    }
    one = rated(customer(**quiet))
    without = rated(customer(**quiet, contact={"route": "none"}))
    assert one.fit.rating == without.fit.rating == "partial"
    assert one.fit.score == without.fit.score
    assert rated(customer(contact={"route": "none"})).fit.rating == "strong"


def test_a_tool_alone_is_no_sign_they_would_buy():
    uses = customer(
        why="Makes chairs",
        proof=[
            {"quote": "We moved to Zendesk", "url": "u", "date": "2026-12-01"},
            {"quote": "Our chairs last", "url": "u"},
        ],
    )
    assert answers(rated(uses))["tools"] == "pass"
    assert rated(uses).fit.rating == "partial"


def test_a_company_that_only_has_a_contact_is_unclear_not_a_possible_match():
    one = rated(customer(why="Makes chairs", proof=[]))
    assert answers(one)["person"] == answers(one)["reachable"] == "pass"
    assert one.fit.rating == "unclear"


def test_a_contact_counts_against_a_company_only_when_it_is_very_important():
    def with_person(importance: int) -> list[FounderCheck]:
        person = FounderCheck(id="p", label="Named", kind="person", importance=importance)
        return [*fit.default_checks([])[:2], person]

    nobody = customer(contact={"route": "none"})
    assert rated(nobody, with_person(3)).fit.rating == "strong"
    assert rated(nobody, with_person(4)).fit.rating == "good"


def test_what_the_pages_do_not_say_is_unknown_and_a_thin_one_is_unclear():
    thin = customer(
        why="Makes chairs",
        customer_type="other",
        proof=[{"quote": "We make chairs", "url": "u", "date": "not a date"}],
        contact={"route": "none"},
    )
    one = rated(thin)
    assert one.fit.rating == "unclear"
    assert answers(one) == {
        "signals": "unknown",
        "recent": "unknown",
        "tools": "unknown",
        "person": "fail",
        "reachable": "fail",
    }


def test_an_old_date_fails_and_an_important_failed_check_lowers_the_rating():
    old = customer(proof=[{"quote": "Hiring DevOps engineers", "url": "u", "date": "2025-01-01"}])
    one = rated(old)
    assert answers(one)["recent"] == "fail"
    assert one.fit.rating == "partial"


def test_the_founders_own_words_pass_or_fail():
    checks = [
        FounderCheck(id="a", label="Uses Zendesk", kind="mentions", words=["zendesk"]),
        FounderCheck(id="b", label="Not hiring", kind="avoid", words=["hiring"]),
        FounderCheck(id="c", label="Has a mobile app", kind="mentions", words=["app"]),
    ]
    one = rated(customer(), checks)
    assert answers(one) == {"a": "pass", "b": "fail", "c": "unknown"}
    assert one.fit.rating == "good"


def test_words_are_needed_and_ids_are_their_own():
    with pytest.raises(ValidationError):
        FounderCheck(id="a", label="x", kind="mentions")
    check = FounderCheck(id="a", label="x", kind="person")
    with pytest.raises(ValidationError):
        FounderChecksIn(checks=[check, check])


async def test_saved_checks_rate_the_run(db_session, queue):  # noqa: F811
    user_id, goal, product = await _founder(db_session, "checks@founder.test")
    await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    ids = {"goal_id": goal.id, "product_id": product.id, "user_id": user_id, "db": db_session}

    start = await routes_fit.get_checks(**ids)
    assert start.saved is False and start.checks

    mine = FounderCheck(id="mine", label="Named person", kind="person")
    await routes_fit.save_checks(body=FounderChecksIn(checks=[mine]), **ids)
    assert (await routes_fit.get_checks(**ids)).saved is True

    run = await founder_service.get_latest_run(
        db_session, user_id=user_id, goal_id=goal.id, product_id=product.id
    )
    assert [r.id for r in run.customers[0].checks] == ["mine"]
    assert run.customers[0].fit is not None

    other = await make_user(db_session, "other@founder.test")
    with pytest.raises(AppError):
        await routes_fit.get_checks(**{**ids, "user_id": other})
