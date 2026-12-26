"""A founder writes to a customer: the customer becomes a person, the message
is written from the product and the quotes, and nothing is saved when the
draft breaks the rules. Against the real test database, with the model
replaced by a fake."""

from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.db import pipeline_run as pipeline_run_db
from app.goals import dispatch
from app.goals import service as goals_service
from app.goals.schemas import GoalCreate
from app.journeys.founder import outreach as founder_outreach
from app.journeys.founder import service as founder_service
from app.journeys.founder.schemas import FounderProductIn
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.pipelines.founder_customers.db import founder_results as results_db
from app.pipelines.founder_customers.models.founder_contact import FounderContact
from app.pipelines.founder_customers.schemas.founder import Competitor, Customer
from app.pipelines.founder_customers.schemas.outreach import CustomerSite
from app.pipelines.founder_customers.services import outreach_contacts as contacts
from app.schemas.dossier import HomepageResult
from app.schemas.outreach import DraftedOutreach
from app.schemas.people import PersonStage
from app.services import outreach as outreach_service
from app.services import outreach_founder, people_records
from tests.career_arc_builders import FakeRedis
from tests.founder_customers.test_runs import PROFILE
from tests.helpers import make_user
from tests.test_outreach import (
    FOUNDER_ANSWER,
    FakeProvider,
    _make_company,
    _make_person,
    _make_profile,
)

_ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"

KODEKLOUD = {
    "name": "KodeKloud",
    "website": "https://kodekloud.com/",
    "about": "DevOps courses with hands-on labs.",
}
CUSTOMER = {
    "kind": "company",
    "name": "Acme Cloud",
    "url": "https://www.AcmeCloud.io/team/",
    "customer_type": "moving-to-containers",
    "why": "Acme Cloud is hiring three DevOps engineers who need to learn Docker.",
    "rank": 1,
    "proof": [
        {
            "quote": "Trusted by teams like Acme Cloud",
            "url": "https://www.kodekloud.com/customers",
        },
        {"quote": "We are hiring Docker engineers", "url": "https://acmecloud.io/jobs"},
    ],
    "found_by": ["competitor_customers", "job_posts"],
    "contact": {
        "route": "email",
        "person": {
            "name": "Maya Rao",
            "title": "Head of Platform",
            "source_url": "https://acmecloud.io/team",
            "own_site": True,
        },
        "email": {"value": "maya@acmecloud.io", "status": "verified", "found_by": "hunter"},
    },
}
GOOD = DraftedOutreach(
    email_subject="Docker practice for Acme Cloud's new hires",
    email_body=(
        "Hi Maya,\n\nYou are hiring Docker engineers, so your new hires will need to learn it "
        "fast. LabSprint gives each learner short lessons and a hands-on lab in the browser, "
        "so they practise on real containers instead of reading about them. Would it help if I "
        "sent a short example lab for your team?\n\nRegards,\nAda Lovelace"
    ),
    linkedin_message="Hi Maya, you are hiring Docker engineers. LabSprint gives new hires labs.",
)


def customer(**changes) -> Customer:
    value = {**CUSTOMER, **changes}
    return Customer.model_validate(value)


def competitors() -> list[Competitor]:
    return [Competitor.model_validate(KODEKLOUD)]


@pytest.fixture(autouse=True)
def site(monkeypatch) -> dict:
    """The customer's home page. No test goes to the web."""
    pages: dict = {"asked": []}

    async def fetch(domain, client=None):
        pages["asked"].append(domain)
        if "page" not in pages:
            raise httpx.ConnectError("down")
        return pages["page"]

    monkeypatch.setattr(outreach_founder, "fetch_homepage", fetch)
    return pages


@pytest.fixture
def queue(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: fake)
    return fake


async def _founder(db_session, email="writer@founder.test", title="Find customers"):
    user_id = await make_user(db_session, email)
    await _make_profile(db_session, user_id)
    goal = await goals_service.create_goal(
        db_session, user_id=user_id, body=GoalCreate(journey="founder", title=title, intent=PROFILE)
    )
    listed = await founder_service.list_products(db_session, user_id=user_id, goal_id=goal.id)
    return user_id, goal, listed.items[0]


async def _finished_run(db_session, user_id, goal, product_id, customers):
    run = await founder_service.start_run(
        db_session, user_id=user_id, goal_id=goal.id, product_id=product_id
    )
    await results_db.save_founder_result(
        db_session,
        user_id=user_id,
        pipeline_run_id=run.id,
        result={
            "competitors": [KODEKLOUD],
            "customers": customers,
        },
    )
    await pipeline_run_db.mark_finished(db_session, run_id=run.id, status="completed")
    return run


async def _contact(db_session, user_id, goal, product_id, run, rank=1):
    return await founder_outreach.start_contact(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        product_id=product_id,
        run_id=run.id,
        rank=rank,
    )


async def _written(db_session, user_id, goal, person_id, provider=None, sequence_index=0):
    provider = provider or FakeProvider(GOOD)
    drafts = await outreach_service.draft_outreach(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        person_id=person_id,
        provider=provider,
        sequence_index=sequence_index,
    )
    return provider, drafts


class Sequence:
    """A fake model that answers each call in turn."""

    def __init__(self, *answers: DraftedOutreach) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.instructions: list[str | None] = []

    async def generate_structured(self, prompt, schema, *, instructions=None):
        self.prompts.append(prompt)
        self.instructions.append(instructions)
        return self.answers.pop(0)


# --- the key and the helpers ---------------------------------------------------


@pytest.mark.parametrize(
    ("url", "kind", "name", "key"),
    [
        ("https://www.AcmeCloud.io/team/", "company", "Acme", "acmecloud.io/team"),
        ("acmecloud.io", "company", "Acme", "acmecloud.io"),
        ("https://acmecloud.io/", "company", "Acme", "acmecloud.io"),
        ("https://acmecloud.io/a?x=1#top", "company", "Acme", "acmecloud.io/a"),
        (None, "place", " Blue Door Cafe ", "place:blue door cafe"),
    ],
)
def test_the_customer_key_follows_the_rule(url, kind, name, key):
    assert contacts.customer_key(customer(url=url, kind=kind, name=name)) == key


@pytest.mark.parametrize(
    ("contact", "expected"),
    [
        (
            {"route": "email", "email": {"value": "a@b.co", "status": "verified"}},
            ("a@b.co", "verified"),
        ),
        (
            {
                "route": "email",
                "email": {"value": "a@b.co", "status": "not_checked", "found_by": "website"},
            },
            ("a@b.co", "published"),
        ),
        (
            {"route": "email", "email": {"value": "a@b.co", "status": "risky"}},
            ("a@b.co", "unverified"),
        ),
        (
            {
                "route": "email",
                "email": {"value": "a@b.co", "status": "not_checked", "found_by": "hunter"},
            },
            ("a@b.co", "unknown"),
        ),
        ({"route": "email", "email": {"value": None, "status": "not_found"}}, (None, None)),
        ({"route": "email", "email": {"value": "a@b.co", "status": "not_found"}}, (None, None)),
        ({"route": "phone"}, (None, None)),
    ],
)
def test_the_email_status_follows_the_mapping(contact, expected):
    assert contacts.email_status_for(customer(contact=contact)) == expected


def test_competitors_are_those_whose_own_page_lists_the_customer():
    [listed] = contacts.listing_competitors(customer(), competitors())
    assert listed.name == "KodeKloud"
    assert listed.proof_url == "https://www.kodekloud.com/customers"
    assert contacts.listing_competitors(customer(found_by=["job_posts"]), competitors()) == []
    elsewhere = customer(proof=[{"quote": "q", "url": "https://other.dev/customers"}])
    assert contacts.listing_competitors(elsewhere, competitors()) == []


# --- saving a customer as a person ----------------------------------------------


async def test_a_customer_becomes_a_person_with_its_facts(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])

    out = await _contact(db_session, user_id, goal, product.id, run)

    assert out.status == "none" and out.named_buyer is True
    assert (out.name, out.title) == ("Maya Rao", "Head of Platform")
    assert (out.email, out.email_status) == ("maya@acmecloud.io", "verified")
    assert out.customer_key == "acmecloud.io/team"
    assert [c.name for c in out.competitors] == ["KodeKloud"]
    person = await db_session.get(Person, out.person_id)
    assert person.company_id is None and person.role_category == "other"
    assert person.org_name == "Acme Cloud" and person.org_domain == "acmecloud.io"
    assert person.found_by == ["competitor_customers", "job_posts"]


async def test_a_customer_without_a_buyer_is_written_by_its_own_name(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    bare = {
        **CUSTOMER,
        "contact": {"route": "contact_form", "link": "https://acmecloud.io/contact"},
    }
    run = await _finished_run(db_session, user_id, goal, product.id, [bare])

    out = await _contact(db_session, user_id, goal, product.id, run)

    assert out.named_buyer is False and out.name == "Acme Cloud"
    assert out.email is None and out.email_status is None


async def test_the_same_customer_twice_is_one_person(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])

    first = await _contact(db_session, user_id, goal, product.id, run)
    second = await _contact(db_session, user_id, goal, product.id, run)

    assert first.person_id == second.person_id
    people = (await db_session.execute(select(Person).where(Person.user_id == user_id))).all()
    rows = (await db_session.execute(select(FounderContact))).all()
    assert len(people) == 1 and len(rows) == 1


async def test_two_products_never_share_a_person(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    other = await founder_service.create_product(
        db_session, user_id=user_id, goal_id=goal.id, body=FounderProductIn(intent=PROFILE)
    )
    run_a = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    run_b = await _finished_run(db_session, user_id, goal, other.id, [CUSTOMER])

    a = await _contact(db_session, user_id, goal, product.id, run_a)
    b = await _contact(db_session, user_id, goal, other.id, run_b)

    assert a.person_id != b.person_id
    listed = await founder_outreach.list_contacts(db_session, user_id=user_id, goal_id=goal.id)
    assert [item.person_id for item in listed] == [b.person_id, a.person_id]


async def test_another_user_goal_product_or_rank_is_not_found(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    stranger = await make_user(db_session, "stranger@founder.test")
    other_goal = await goals_service.create_goal(
        db_session,
        user_id=user_id,
        body=GoalCreate(journey="founder", title="Second goal", intent=PROFILE),
    )
    other_product = (
        await founder_service.list_products(db_session, user_id=user_id, goal_id=other_goal.id)
    ).items[0]

    for args in (
        {"user_id": stranger, "goal_id": goal.id, "product_id": product.id, "run_id": run.id},
        {"user_id": user_id, "goal_id": other_goal.id, "product_id": product.id, "run_id": run.id},
        {"user_id": user_id, "goal_id": goal.id, "product_id": other_product.id, "run_id": run.id},
        {"user_id": user_id, "goal_id": goal.id, "product_id": product.id, "run_id": uuid4()},
        {
            "user_id": user_id,
            "goal_id": goal.id,
            "product_id": product.id,
            "run_id": run.id,
            "rank": 9,
        },
    ):
        with pytest.raises(AppError) as caught:
            await founder_outreach.start_contact(db_session, **{"rank": 1, **args})
        assert caught.value.status_code == 404
    with pytest.raises(AppError) as caught:
        await founder_outreach.list_contacts(db_session, user_id=stranger, goal_id=goal.id)
    assert caught.value.status_code == 404


async def test_an_email_the_founder_typed_is_kept_when_the_customer_is_saved_again(
    db_session, queue
):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    out = await _contact(db_session, user_id, goal, product.id, run)

    typed = await founder_outreach.set_email(
        db_session, user_id=user_id, goal_id=goal.id, person_id=out.person_id, email="Me@Mine.test"
    )
    assert (typed.email, typed.email_status) == ("me@mine.test", "unverified")
    again = await _contact(db_session, user_id, goal, product.id, run)

    assert (again.email, again.email_status) == ("me@mine.test", "unverified")


async def test_a_sent_message_keeps_the_recipient_as_it_was(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    out = await _contact(db_session, user_id, goal, product.id, run)
    await _written(db_session, user_id, goal, out.person_id)
    await outreach_db.mark_sent(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        person_id=out.person_id,
        channel="email",
        sequence_index=0,
    )
    changed = {
        **CUSTOMER,
        "contact": {
            **CUSTOMER["contact"],
            "person": {
                "name": "Someone Else",
                "title": "CEO",
                "source_url": "https://acmecloud.io/x",
                "own_site": True,
            },
            "email": {"value": "other@acmecloud.io", "status": "verified"},
        },
    }
    await results_db.save_founder_result(
        db_session,
        user_id=user_id,
        pipeline_run_id=run.id,
        result={"competitors": [KODEKLOUD], "customers": [changed]},
    )

    again = await _contact(db_session, user_id, goal, product.id, run)

    assert (again.name, again.title, again.email) == (
        "Maya Rao",
        "Head of Platform",
        "maya@acmecloud.io",
    )
    assert again.customer.contact.person.name == "Someone Else"


async def test_the_status_goes_from_draft_to_replied(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    out = await _contact(db_session, user_id, goal, product.id, run)

    async def status() -> str:
        listed = await founder_outreach.list_contacts(db_session, user_id=user_id, goal_id=goal.id)
        return listed[0].status

    assert await status() == "none"
    await _written(db_session, user_id, goal, out.person_id)
    assert await status() == "draft"
    await db_session.execute(
        update(OutreachDraft)
        .where(OutreachDraft.person_id == out.person_id, OutreachDraft.channel == "email")
        .values(scheduled_for=sa.func.now())
    )
    assert await status() == "scheduled"
    await outreach_db.mark_sent(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        person_id=out.person_id,
        channel="email",
        sequence_index=0,
    )
    assert await status() == "sent"
    for stage, expected in (
        (PersonStage.contacted, "contacted"),
        (PersonStage.replied, "replied"),
    ):
        await people_records.update_person_stage(
            db_session,
            user_id=user_id,
            goal_id=goal.id,
            person_id=out.person_id,
            new_stage=stage,
        )
        assert await status() == expected


# --- the writer ------------------------------------------------------------------


async def test_the_prompt_has_the_product_the_quotes_and_the_competitor(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    out = await _contact(db_session, user_id, goal, product.id, run)

    provider, drafts = await _written(db_session, user_id, goal, out.person_id)

    [prompt] = provider.prompts
    assert prompt.startswith("You are the founder of the product")
    for fact in (
        "LabSprint",
        "Short lessons plus hands-on labs in the browser.",
        "Ada Lovelace",
        "Trusted by teams like Acme Cloud",
        "We are hiring Docker engineers",
        "Listed as a customer on KodeKloud",
        "Maya Rao",
        "Head of Platform",
        "start with exactly this line: 'Hi Maya,'",
    ):
        assert fact in prompt
    assert [d.channel for d in drafts] == ["email", "linkedin"]


async def test_a_customer_with_no_name_gets_the_team_greeting(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    bare = {**CUSTOMER, "contact": {"route": "contact_form", "link": "https://acmecloud.io/c"}}
    run = await _finished_run(db_session, user_id, goal, product.id, [bare])
    out = await _contact(db_session, user_id, goal, product.id, run)
    team = DraftedOutreach(
        email_subject="Docker labs for Acme Cloud",
        email_body=(
            "Hi Acme Cloud team,\n\nYou are hiring Docker engineers.\n\nRegards,\nAda Lovelace"
        ),
        linkedin_message="Hi Acme Cloud team, you are hiring Docker engineers.",
    )

    provider, _ = await _written(db_session, user_id, goal, out.person_id, FakeProvider(team))

    assert "'Hi Acme Cloud team,'" in provider.prompts[0]


async def test_a_wrong_greeting_is_refused_and_nothing_is_saved(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    out = await _contact(db_session, user_id, goal, product.id, run)
    wrong = GOOD.model_copy(update={"email_body": GOOD.email_body.replace("Hi Maya,", "Hi there,")})
    provider = Sequence(wrong, wrong, wrong)

    with pytest.raises(AppError) as caught:
        await _written(db_session, user_id, goal, out.person_id, provider)

    assert caught.value.code == "draft_not_usable"
    assert len(provider.prompts) == 3 and "Hi Maya," in provider.prompts[1]
    assert (await db_session.execute(select(OutreachDraft))).all() == []


async def test_an_invented_number_is_retried_with_the_reason(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    out = await _contact(db_session, user_id, goal, product.id, run)
    invented = GOOD.model_copy(
        update={"email_body": GOOD.email_body.replace("short lessons", "400 short lessons")}
    )
    provider = Sequence(invented, GOOD)

    _, drafts = await _written(db_session, user_id, goal, out.person_id, provider)

    assert len(drafts) == 2
    assert "the number 400" in provider.prompts[1]


async def test_an_invented_number_that_keeps_coming_back_fails_and_saves_nothing(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    out = await _contact(db_session, user_id, goal, product.id, run)
    invented = GOOD.model_copy(update={"linkedin_message": "Hi Maya, 90% of teams love us."})

    with pytest.raises(AppError) as caught:
        await _written(
            db_session, user_id, goal, out.person_id, Sequence(invented, invented, invented)
        )

    assert caught.value.code == "draft_not_usable"
    assert (await db_session.execute(select(OutreachDraft))).all() == []


async def test_a_placeholder_is_refused(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    out = await _contact(db_session, user_id, goal, product.id, run)
    bracket = GOOD.model_copy(update={"email_subject": "A lab for [Company]"})
    provider = Sequence(bracket, GOOD)

    await _written(db_session, user_id, goal, out.person_id, provider)

    assert "placeholder" in provider.prompts[1]


async def test_a_follow_up_uses_the_same_facts(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    out = await _contact(db_session, user_id, goal, product.id, run)
    await _written(db_session, user_id, goal, out.person_id)
    follow = DraftedOutreach(
        email_subject="One more idea for Acme Cloud",
        email_body=(
            "Hi Maya,\n\nA short example lab is ready if you want it.\n\nRegards,\nAda Lovelace"
        ),
        linkedin_message="Hi Maya, a short example lab is ready if you want it.",
    )

    provider, drafts = await _written(
        db_session, user_id, goal, out.person_id, FakeProvider(follow), sequence_index=1
    )

    [prompt] = provider.prompts
    assert "follow-up #1" in prompt and "LabSprint" in prompt and "Trusted by teams" in prompt
    assert {d.sequence_index for d in drafts} == {1}


async def test_an_older_founder_person_with_a_company_reads_the_product_row(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    company = await _make_company(db_session, user_id, domain="oldco.com", goal_id=goal.id)
    person = await _make_person(db_session, user_id, company.id)
    await db_session.execute(update(Person).where(Person.id == person.id).values(goal_id=goal.id))
    await db_session.commit()

    provider, _ = await _written(db_session, user_id, goal, person.id, FakeProvider(FOUNDER_ANSWER))

    [prompt] = provider.prompts
    assert "The sender is building the product" in provider.instructions[0]
    assert "LabSprint" in prompt and "Short lessons plus hands-on labs" in prompt


GOVSTAR_HEADLINE = "GovStar | https://govstar.us | Remote | Data Engineer | U.S. Citizens"
GOVSTAR = {
    "kind": "company",
    "name": "GovStar",
    "url": "https://govstar.us",
    "customer_type": "moving-to-containers",
    "why": 'Found by Hacker News hiring posts. Matches "Data Engineer".',
    "rank": 1,
    "proof": [{"quote": GOVSTAR_HEADLINE, "url": "https://news.ycombinator.com/item?id=1"}],
    "found_by": ["hn_posts"],
    "contact": {"route": "none"},
}
GOVSTAR_PAGE = HomepageResult(
    url="https://govstar.us/",
    final_url="https://www.govstar.us/",
    status_code=200,
    title="GovStar",
    description="All-Star Customers & Legendary Teams",
    headings=["Origin Story"],
    word_count=20,
    body_text="We build digital services and train teams for the U.S. Government. " * 60,
)


def _govstar_draft(body: str) -> DraftedOutreach:
    return DraftedOutreach(
        email_subject="Training for your data engineer",
        email_body=f"Hi GovStar team,\n\n{body}\n\nRegards,\nAda Lovelace",
        linkedin_message="You build digital services for government. How do new hires learn?",
    )


async def test_the_customers_website_is_read_once_and_reaches_the_prompt(db_session, queue, site):
    site["page"] = GOVSTAR_PAGE
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [GOVSTAR])
    out = await _contact(db_session, user_id, goal, product.id, run)
    good = _govstar_draft("I saw that you build digital services for government.")

    provider, _ = await _written(db_session, user_id, goal, out.person_id, FakeProvider(good))
    await _written(db_session, user_id, goal, out.person_id, FakeProvider(good))

    [prompt] = provider.prompts
    facts = prompt[prompt.index("## Your product") :]
    assert "We build digital services and train teams" in facts
    assert "Found by" not in facts and "Matches" not in facts
    assert facts.index("never copy these lines") < facts.index(GOVSTAR_HEADLINE)
    assert site["asked"] == ["govstar.us"]
    [saved] = await contacts.list_contacts(db_session, user_id=user_id, goal_id=goal.id)
    assert saved.site is not None and saved.site.url == "https://www.govstar.us/"


async def test_a_website_that_is_down_does_not_stop_the_message(db_session, queue, site):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [GOVSTAR])
    out = await _contact(db_session, user_id, goal, product.id, run)
    good = _govstar_draft("I saw that you are hiring a data engineer.")

    provider, drafts = await _written(db_session, user_id, goal, out.person_id, FakeProvider(good))

    assert "own website" not in provider.prompts[0].split("## Your product")[1]
    assert len(drafts) == 2


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (f"{GOVSTAR_HEADLINE}. LabSprint has labs.", "pastes a line"),
        (GOVSTAR_PAGE.body_text[:140], "pastes a line"),
        ("We've helped teams like yours train engineers.", "We've helped"),
        ("LabSprint can streamline your training.", "streamline"),
        ("word " * 140, "too long"),
        ("You must read hundreds of pages.", "hundreds"),
        ("It has short lessons plus hands-on labs in the browser for everyone.", "tagline"),
    ],
)
def test_a_lazy_message_is_refused(body, reason):
    facts = outreach_founder.FounderFacts(
        product={
            "name": "LabSprint",
            "one_liner": "Short lessons plus hands-on labs in the browser for everyone.",
        },
        sender="Ada Lovelace",
        customer=Customer.model_validate(GOVSTAR),
        site=CustomerSite(url="https://govstar.us", text=GOVSTAR_PAGE.body_text),
    )
    found = outreach_founder.check(_govstar_draft(body), facts)
    assert found is not None and reason in found


def test_a_line_break_written_as_text_becomes_a_line_break():
    raw = outreach_founder.FounderDrafted(
        customer_does="",
        customer_need="",
        product_help="",
        email_subject="Real\u2011time data",
        email_body="Hi GovStar team,\\n\\nHello.\\nRegards,\\nAda",
        linkedin_message="Hello.",
    )
    tidied = outreach_founder.tidy(raw)
    assert tidied.email_body == "Hi GovStar team,\n\nHello.\n\nRegards,\nAda"
    assert tidied.email_subject == "Real-time data"


def test_only_a_customers_own_site_is_read():
    shared = Customer.model_validate({**GOVSTAR, "url": "https://github.com/govstar"})
    assert asyncio.run(outreach_founder.read_site(shared)) is None


# --- the migration ---------------------------------------------------------------


async def test_the_migration_goes_down_and_up(test_database_url):
    async def has_table() -> bool:
        engine = create_async_engine(test_database_url)
        try:
            async with engine.connect() as connection:
                return await connection.run_sync(
                    lambda conn: sa.inspect(conn).has_table("founder_contacts")
                )
        finally:
            await engine.dispose()

    config = Config(str(_ALEMBIC_INI))
    config.attributes["configure_url"] = test_database_url
    try:
        await asyncio.to_thread(command.downgrade, config, "a3c8e1f2b4d6")
        assert await has_table() is False
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
    assert await has_table() is True


async def test_the_gmail_conversation_of_the_first_email_is_passed_on(db_session, queue):
    user_id, goal, product = await _founder(db_session)
    run = await _finished_run(db_session, user_id, goal, product.id, [CUSTOMER])
    out = await _contact(db_session, user_id, goal, product.id, run)
    await _written(db_session, user_id, goal, out.person_id)

    async def thread() -> str | None:
        listed = await founder_outreach.list_contacts(db_session, user_id=user_id, goal_id=goal.id)
        return listed[0].gmail_thread_id

    assert await thread() is None
    await db_session.execute(
        update(OutreachDraft)
        .where(OutreachDraft.person_id == out.person_id, OutreachDraft.channel == "email")
        .values(sent_at=sa.func.now(), gmail_thread_id="thread-1")
    )
    assert await thread() == "thread-1"


def test_how_a_company_was_found_is_kept_out_of_the_facts():
    why = 'Mentions "Data Engineer", "Kubernetes". Looks like your kind of customer. They hire.'

    assert outreach_founder._SEARCH_NOTES.sub("", why).strip() == "They hire."
