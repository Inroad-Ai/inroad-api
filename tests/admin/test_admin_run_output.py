"""What the run page shows as a run's input and output."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.admin_panel import run_output, runs
from app.models.company import Company
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.models.pipeline_step import PipelineStep
from app.pipelines.founder_customers.models.founder_result import FounderResult
from app.pipelines.meet_people.models.meet_people import MeetPeopleResult
from tests.goal_helpers import goal_id_for
from tests.test_contacts import _owner

CUSTOMER = {
    "kind": "company",
    "name": "Acme",
    "url": "https://acme.example",
    "customer_type": "small-shops",
    "why": "They sell online.",
    "rank": 2,
    "proof": [{"quote": "We sell online", "url": "https://acme.example/about"}],
    "found_with": [{"source": "web_search", "query": "online shops"}],
    "phone": "+1 555 0100",
    "contact": {
        "route": "email",
        "person": {
            "name": "Dana Private",
            "title": "Owner",
            "source_url": "https://acme.example/team/dana-private",
            "own_site": True,
        },
        "email": {"value": "dana@acme.example", "status": "verified"},
    },
}


async def _run(db, kind: str, *, params=None, status: str = "completed", **values) -> PipelineRun:
    user_id = await _owner(db, f"{uuid4().hex[:8]}@example.com")
    run = PipelineRun(
        user_id=user_id,
        goal_id=await goal_id_for(db, user_id),
        kind=kind,
        status=status,
        params=params,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        **values,
    )
    db.add(run)
    await db.flush()
    return run


async def _store(db, run: PipelineRun, result: dict) -> None:
    db.add(FounderResult(user_id=run.user_id, pipeline_run_id=run.id, result=result))
    await db.flush()


def _inputs(detail) -> dict[str, list[str]]:
    return {fact.label: fact.values for fact in detail.input}


async def test_a_customer_search_shows_what_was_asked_and_what_was_found(db_session):
    profile = {
        "product": {"name": "Shopkit", "one_liner": "A till for small shops"},
        "customer_types": [{"name": "Shops", "description": "Small online shops"}],
        "where": {"scope": "countries", "countries": ["GB"], "cities": []},
        "exclude": {"companies": ["Oldco"], "kinds": ["giants"]},
    }
    run = await _run(db_session, "founder_customers", params={"profile": profile})
    first = CUSTOMER | {"name": "First", "rank": 1}
    await _store(
        db_session,
        run,
        {
            "customers": [CUSTOMER, first, CUSTOMER | {"name": "Later", "checked": False}],
            "competitors": [
                {"name": "Rival", "website": "https://rival.example", "about": "Tills"}
            ],
            "investors": [],
            "stats": {"candidates": 9, "removed": {"not_a_fit": 4}},
            "notes": ["Few shops list a contact."],
        },
    )

    detail = await runs.detail(db_session, run.id)

    assert _inputs(detail) == {
        "Product": ["Shopkit"],
        "What it is": ["A till for small shops"],
        "Customers to find": ["Shops: Small online shops"],
        "Where": ["GB"],
        "Left out": ["Oldco", "Giants"],
    }
    groups = {group.key: group for group in detail.output.groups}
    assert [item.title for item in groups["customers"].items] == ["First", "Acme"]
    assert [item.title for item in groups["unchecked"].items] == ["Later"]
    assert groups["investors"].total == 0
    acme = groups["customers"].items[1]
    assert acme.reason == "They sell online."
    assert acme.found_by == ["Web search: online shops"]
    assert acme.sources[0].url == "https://acme.example/about"
    assert [(fact.label, fact.values) for fact in detail.output.removed] == [("Not a fit", ["4"])]
    assert detail.output.notes == ["Few shops list a contact."]


async def test_the_output_never_names_a_person_or_gives_an_address(db_session):
    run = await _run(db_session, "founder_customers", params={})
    person = CUSTOMER | {
        "kind": "person",
        "name": "Sam Creator",
        "url": "https://sam-creator.example",
    }
    await _store(db_session, run, {"customers": [CUSTOMER, person]})

    shown = (await runs.detail(db_session, run.id)).output.model_dump_json()

    for private in ("Dana", "dana", "555", "Creator", "creator"):
        assert private not in shown
    assert "S. C." in shown
    assert "Owner" in shown


async def test_a_product_read_shows_each_answer_with_its_page(db_session):
    run = await _run(db_session, "founder_product_read", params={"website": "https://a.example"})
    said = {"value": "Shopkit", "quote": "Meet Shopkit", "url": "https://a.example"}
    await _store(
        db_session,
        run,
        {
            "product": {"name": said, "segments": [{"name": "Shops", "why": "Named", "url": ""}]},
            "pages": [{"url": "https://a.example", "title": "Home", "page_type": "home"}],
        },
    )

    detail = await runs.detail(db_session, run.id)

    assert _inputs(detail) == {"Website to read": ["https://a.example"]}
    groups = {group.key: group.items for group in detail.output.groups}
    assert (groups["product"][0].title, groups["product"][0].summary) == ("Name", "Shopkit")
    assert groups["product"][0].sources[0].quote == "Meet Shopkit"
    assert groups["segments"][0].sources == []
    assert groups["pages"][0].title == "Home"


async def test_matched_companies_come_from_this_runs_steps_only(db_session):
    run = await _run(db_session, "company_match")
    owner = {"user_id": run.user_id, "goal_id": run.goal_id}
    found = Company(**owner, domain="found.example", fit_score=80, fit_reasons=["Same stack"])
    db_session.add_all([found, Company(**owner, domain="other.example")])
    await db_session.flush()
    db_session.add(
        PipelineStep(
            pipeline_run_id=run.id,
            step_name="save_matches",
            status="succeeded",
            output={"saved_company_ids": [str(found.id), str(uuid4())]},
        )
    )
    await db_session.flush()

    detail = await runs.detail(db_session, run.id)

    (group,) = detail.output.groups
    assert [(i.title, i.score, i.reason) for i in group.items] == [
        ("found.example", 80, "Same stack")
    ]
    assert detail.output.notes == ["1 matched companies were deleted later."]
    assert detail.input_note is not None


async def test_people_found_are_shown_by_initials(db_session):
    run = await _run(db_session, "meet_people_find", params={"intent": {"who": "Designers"}})
    owner = {"user_id": run.user_id, "goal_id": run.goal_id}
    db_session.add_all(
        [
            Person(
                **owner,
                run_id=run.id,
                name="Dana Private",
                role_category="other",
                title="Designer",
                email="dana@acme.example",
                dedup_key="dana",
                why="Leads design",
            ),
            MeetPeopleResult(
                **owner,
                run_id=run.id,
                counts={"searched": 3, "removed": {"wrong_place": 2}},
                notes=[],
                just_missed=[{"id": "1", "reason": "too_far", "person": {"name": "Kim Hidden"}}],
            ),
        ]
    )
    await db_session.flush()

    detail = await runs.detail(db_session, run.id)

    assert _inputs(detail) == {"Who to meet": ["Designers"]}
    people, missed = detail.output.groups
    assert (people.items[0].title, people.items[0].summary) == ("D. P.", "Designer")
    assert (missed.items[0].title, missed.items[0].reason) == ("K. H.", "Too far")
    shown = detail.output.model_dump_json()
    assert "Private" not in shown and "Hidden" not in shown and "acme.example" not in shown


async def test_a_draft_run_shows_its_messages_without_their_text(db_session):
    person_id = uuid4()
    run = await _run(
        db_session, "outreach_draft", params={"person_id": str(person_id), "sequence_index": 1}
    )
    owner = {"user_id": run.user_id, "goal_id": run.goal_id}
    db_session.add(
        Person(**owner, id=person_id, name="Dana P", role_category="other", dedup_key="dana")
    )
    await db_session.flush()
    for index in (0, 1):
        db_session.add(
            OutreachDraft(
                **owner,
                person_id=person_id,
                channel="email",
                sequence_index=index,
                subject="Private subject",
                body="three private words",
            )
        )
    await db_session.flush()

    detail = await runs.detail(db_session, run.id)

    assert _inputs(detail) == {"Message": ["Follow-up 1"]}
    assert detail.output.groups[0].total == 1
    shown = detail.output.model_dump_json()
    assert "three private words" not in shown and "Private subject" not in shown


async def test_ways_in_never_include_an_email_address(db_session):
    run = await _run(db_session, "job_people_find", params={"company_id": str(uuid4())})
    ways = [
        {"kind": "careers", "label": "Careers page", "value": "https://a.example/jobs"},
        {"kind": "email", "label": "Email", "value": "jobs@a.example"},
    ]
    db_session.add(
        PipelineStep(
            pipeline_run_id=run.id,
            step_name="ways_in",
            status="succeeded",
            output={"found": 2, "ways": ways},
        )
    )
    await db_session.flush()

    output = (await runs.detail(db_session, run.id)).output

    assert output.totals[0].values == ["2"]
    assert [item.url for item in output.groups[1].items] == ["https://a.example/jobs", None]
    assert "jobs@a.example" not in output.model_dump_json()


async def test_a_lookup_shows_which_places_knew_what(db_session):
    run = await _run(db_session, "onboarding_lookup")
    for name, keys in (("github", ["name", "website"]), ("gravatar", [])):
        db_session.add(
            PipelineStep(
                pipeline_run_id=run.id,
                step_name=name,
                status="succeeded",
                output={"rows": len(keys), "keys": keys},
            )
        )
    await db_session.flush()

    (group,) = (await runs.detail(db_session, run.id)).output.groups

    assert [(i.title, i.facts[0].values) for i in group.items] == [("GitHub", ["Name", "Website"])]


@pytest.mark.parametrize("kind", ["founder_customers", "founder_product_read", "meet_people_find"])
async def test_a_run_that_saved_nothing_has_an_empty_output(db_session, kind):
    run = await _run(db_session, kind, error_code="stopped")
    assert (await runs.detail(db_session, run.id)).output.groups == []


async def test_a_result_that_cannot_be_read_says_so(db_session):
    run = await _run(db_session, "founder_customers", params={})
    await _store(db_session, run, {"customers": "not a list"})
    output = (await runs.detail(db_session, run.id)).output
    assert output.groups == []
    assert output.notes == [run_output._UNREADABLE]
