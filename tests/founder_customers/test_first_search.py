"""The first search that follows a read of the founder's website: how the site
fills the product, and when the search starts by itself."""

from __future__ import annotations

from uuid import UUID

import pytest

from app.db import pipeline_run as pipeline_run_db
from app.journeys.founder import service as founder_service
from app.journeys.founder.schemas import FounderIntent
from app.pipelines.founder_customers.jobs import read_product as job_module
from app.pipelines.founder_customers.schemas.product_read import ProductSuggestion
from app.pipelines.founder_customers.services import founder_runs
from app.pipelines.founder_customers.services.product_fill import fill, guess_kind
from tests.founder_customers.test_product_read import _read_body
from tests.founder_customers.test_runs import (  # noqa: F401
    PROFILE,
    FakeSourcing,
    _first_product,
    _goal,
    _patch_session_factory,
    _use_sourcing,
    queue,
)
from tests.helpers import make_user

SITE = "https://www.northcove.example/"


def said(value: str) -> dict:
    return {"value": value, "quote": "", "url": ""}


SAYS = {
    "name": said("Northcove"),
    "one_liner": said("Invoices that chase themselves."),
    "description": said("Northcove sends invoices. It reminds late payers."),
    "category": said("Invoicing software"),
    "kind": "software",
    "price": said("$12 a month"),
    "who_pays": [said("Finance lead")],
    "customers_named": [said("Harbour Foods")],
    "segments": [
        {"name": "Design agencies", "why": "They bill many clients."},
        {"name": "Design agencies!", "why": "They wait long for payment."},
    ],
}


def suggestion(**changes) -> ProductSuggestion:
    return ProductSuggestion.model_validate({**SAYS, **changes})


def test_an_empty_product_is_filled_from_the_site():
    filled = fill(FounderIntent(), suggestion(), SITE)

    assert filled is not None and filled.missing() == []
    assert filled.product.name == "Northcove" and str(filled.product.website) == SITE
    assert [t.id for t in filled.customer_types] == ["design-agencies"]
    assert filled.customer_types[0].buyer_titles == ["Finance lead"]
    assert filled.where.scope == "worldwide"
    assert filled.exclude.companies == ["Harbour Foods"]


def test_what_the_founder_saved_is_kept():
    saved = FounderIntent.model_validate(
        {
            "where": {"scope": "countries", "countries": ["GB"]},
            "exclude": {"companies": ["Acme"], "kinds": ["chains"]},
        }
    )
    filled = fill(saved, suggestion(), SITE)

    assert filled.where.countries == ["GB"]
    assert filled.exclude.companies == ["Acme", "Harbour Foods"]
    assert filled.exclude.kinds == ["chains"]


def test_the_buyer_the_founder_named_is_the_only_one():
    named = {
        "id": "software-schools",
        "kind": "company",
        "name": "Companies that train software engineers",
        "description": "Companies that train software engineers",
        "signals": ["Companies that train software engineers"],
    }
    saved = FounderIntent.model_validate({"customer_types": [named]})

    assert [t.name for t in fill(saved, suggestion(), SITE).customer_types] == [named["name"]]


def test_a_site_that_says_little_still_gives_a_product():
    filled = fill(FounderIntent(), ProductSuggestion(), SITE)

    assert filled.product.name == "northcove.example"
    assert filled.customer_types[0].name == "Buyers of northcove.example"


def test_a_headline_is_not_a_name_and_long_text_is_cut():
    found = suggestion(
        name=said("Get paid on time. Every time."),
        segments=[{"name": "Studios", "why": "x" * 900}],
        features=[said(f"Feature {n}") for n in range(50)],
    )
    filled = fill(FounderIntent(), found, SITE)

    assert filled.product.name == "northcove.example"
    assert len(filled.product.features) == 30
    assert len(filled.customer_types[0].signals[0]) == 200


def test_a_local_place_waits_for_a_city():
    found = suggestion(segments=[{"name": "Dental clinics in Leeds", "why": "They take cards."}])
    assert fill(FounderIntent(), found, SITE) is None

    leeds = FounderIntent.model_validate(
        {"where": {"scope": "cities", "countries": ["GB"], "cities": ["Leeds"]}}
    )
    assert fill(leeds, found, SITE).customer_types[0].kind == "place"


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("Dental clinics in Leeds", "place"),
        ("Bakeries", "place"),
        ("Dental software resellers", "company"),
        ("Online stores", "company"),
        ("Python meetups", "community"),
        ("Clinic owners", "place"),
        ("Owners of dental clinics", "place"),
        ("Clinics of Karachi", "place"),
        ("Private clinics Lahore", "place"),
        ("Dental practices", "place"),
        ("Medical centres", "place"),
        ("Medical software", "company"),
        ("Clinics software vendors", "company"),
        ("Law practices", "company"),
        ("Data centers", "company"),
        ("", "company"),
    ],
)
def test_the_kind_is_guessed_from_the_main_word(name, kind):
    assert guess_kind(name) == kind


async def _read(db_session, monkeypatch, email, *, then_search=True, intent=None, product=SAYS):
    _patch_session_factory(monkeypatch, db_session)
    user_id = await make_user(db_session, email)
    goal = await _goal(db_session, user_id, intent={} if intent is None else intent)
    saved = await _first_product(db_session, user_id, goal)
    run = await founder_service.start_product_read(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        product_id=saved.id,
        website=SITE,
        then_search=then_search,
    )
    _use_sourcing(monkeypatch, FakeSourcing(_read_body(str(run.id), product=product)))
    await job_module.read_product_job({}, str(run.id), str(user_id), str(goal.id))
    search = await pipeline_run_db.get_latest_run(
        db_session, user_id=user_id, goal_id=goal.id, kind=founder_runs.KIND, subject=run.subject
    )
    read = await founder_service.get_latest_product_read(
        db_session, user_id=user_id, goal_id=goal.id, product_id=UUID(run.subject)
    )
    return search, read, await _first_product(db_session, user_id, goal)


async def test_the_search_starts_once_the_site_is_read(db_session, queue, monkeypatch):  # noqa: F811
    search, read, product = await _read(db_session, monkeypatch, "first-yes@example.com")

    assert read.status == "completed" and read.then_search
    assert product.intent.product.name == "Northcove"
    assert search is not None and search.params["profile"]["product"]["name"] == "Northcove"
    assert [job[0] for job in queue.enqueued].count("find_customers_job") == 1


async def test_a_plain_read_starts_nothing(db_session, queue, monkeypatch):  # noqa: F811
    search, read, product = await _read(
        db_session, monkeypatch, "first-no@example.com", then_search=False
    )
    assert search is None and not read.then_search and product.intent.product is None


async def test_a_filled_in_product_is_not_searched_again(db_session, queue, monkeypatch):  # noqa: F811
    search, _, product = await _read(
        db_session, monkeypatch, "first-full@example.com", intent=PROFILE
    )
    assert search is None and product.intent.product.name == "LabSprint"


async def test_a_site_with_nothing_to_read_starts_nothing(db_session, queue, monkeypatch):  # noqa: F811
    search, read, _ = await _read(db_session, monkeypatch, "first-empty@example.com", product=None)
    assert search is None and read.status == "completed"


async def test_a_search_that_cannot_start_keeps_the_read(db_session, queue, monkeypatch):  # noqa: F811
    async def broken(*args, **kwargs):
        raise RuntimeError("queue is down")

    monkeypatch.setattr(founder_service, "start_run", broken)
    search, read, _ = await _read(db_session, monkeypatch, "first-broken@example.com")

    assert search is None and read.status == "completed" and read.product.name.value == "Northcove"
