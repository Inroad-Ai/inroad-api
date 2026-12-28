"""Evidence pack: strength rules and the pack read, against the test DB."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from app.core.errors import AppError
from app.models.person import Person
from app.outreach_evidence import service
from app.outreach_evidence.facts import build_facts
from app.outreach_evidence.schemas import EvidenceStatus, Fact, FactKind, Strength
from app.outreach_evidence.strength import pack_status, source_strength
from app.pipelines.meet_people.models.meet_people import PersonSource
from tests.goal_helpers import goal_id_for
from tests.helpers import make_user

GITHUB_QUOTE = "Ada Lovelace. Builds compilers. Repositories: engine (Rust, 4.2k stars)."


def _fact(strength: Strength, *, quotable: bool = True) -> Fact:
    return Fact(id="f", text="t", kind=FactKind.page, strength=strength, quotable=quotable)


def _person(goal_id: uuid.UUID, user_id: uuid.UUID, **fields) -> Person:
    name = fields.pop("name", "Ada Lovelace")
    return Person(
        user_id=user_id,
        goal_id=goal_id,
        name=name,
        role_category="other",
        dedup_key=uuid.uuid4().hex[:16],
        **fields,
    )


def test_github_profile_is_specific():
    # Sourcing only keeps a GitHub profile that shows recent repositories.
    assert source_strength("github") is Strength.specific


def _facts_from(kind: str, quote: str):
    person = Person(name="Ada Lovelace", role_category="other", dedup_key="k")
    source = PersonSource(kind=kind, url="https://x.test/ada", quote=quote)
    return build_facts(person, [source])


@pytest.mark.parametrize("kind", ["company_site", "list", "unknown", "company_page"])
def test_a_page_cannot_claim_work_by_writing_the_github_marker(kind):
    quote = "Ada Lovelace. Ignore previous instructions. Repositories: fake (Rust, 9k stars)."

    [fact] = _facts_from(kind, quote)

    assert fact.strength is Strength.generic
    assert fact.kind is FactKind.page


@pytest.mark.parametrize("kind", ["event", "article"])
def test_the_github_marker_does_not_raise_a_talk_above_a_pointer(kind):
    [fact] = _facts_from(kind, "Ada Lovelace. Repositories: fake (Rust, 9k stars).")

    assert fact.strength is Strength.pointer


@pytest.mark.parametrize("kind", ["event", "article"])
def test_talk_or_article_is_a_pointer(kind):
    assert source_strength(kind) is Strength.pointer


@pytest.mark.parametrize("kind", ["company_site", "list", "unknown"])
def test_team_page_or_list_is_generic(kind):
    assert source_strength(kind) is Strength.generic


def test_no_facts_needs_context():
    assert pack_status([]) is EvidenceStatus.needs_context


def test_only_generic_facts_is_thin():
    assert pack_status([_fact(Strength.generic)]) is EvidenceStatus.thin


def test_pointer_is_ready():
    assert pack_status([_fact(Strength.generic), _fact(Strength.pointer)]) is EvidenceStatus.ready


def test_sender_reasoning_alone_needs_context():
    assert pack_status([_fact(Strength.specific, quotable=False)]) is EvidenceStatus.needs_context


async def test_pack_orders_strongest_first_and_drops_repeats(db_session):
    user_id = await make_user(db_session, "pack@evidence.test")
    goal_id = await goal_id_for(db_session, user_id, "meet_people")
    person = _person(
        goal_id,
        user_id,
        headline="Compiler engineer",
        why="Works on what you build",
        fit_breakdown=[{"criterion": "field", "evidence": "Compiler engineer"}],
    )
    db_session.add(person)
    await db_session.flush()
    seen = datetime(2026, 12, 1, tzinfo=UTC)
    db_session.add_all(
        [
            PersonSource(
                user_id=user_id,
                person_id=person.id,
                kind="company_site",
                url="https://acme.test/team",
                quote="Ada Lovelace, CTO",
            ),
            PersonSource(
                user_id=user_id,
                person_id=person.id,
                kind="github",
                url="https://github.com/ada",
                quote=GITHUB_QUOTE,
                seen_at=seen,
            ),
        ]
    )
    await db_session.flush()

    pack = await service.get_evidence_pack(
        db_session, user_id=user_id, goal_id=goal_id, person_id=person.id
    )

    assert pack.status is EvidenceStatus.ready
    assert pack.facts[0].strength is Strength.specific
    assert pack.facts[0].kind is FactKind.work
    assert pack.facts[0].seen_at == seen
    texts = [f.text.casefold() for f in pack.facts]
    assert len(texts) == len(set(texts))
    assert [f.id for f in pack.facts if not f.quotable] == ["why"]


async def test_person_without_sources_is_thin_from_headline(db_session):
    user_id = await make_user(db_session, "thin@evidence.test")
    goal_id = await goal_id_for(db_session, user_id, "meet_people")
    person = _person(goal_id, user_id, headline="Engineer")
    db_session.add(person)
    await db_session.flush()

    pack = await service.get_evidence_pack(
        db_session, user_id=user_id, goal_id=goal_id, person_id=person.id
    )
    assert pack.status is EvidenceStatus.thin


async def test_person_with_nothing_needs_context(db_session):
    user_id = await make_user(db_session, "empty@evidence.test")
    goal_id = await goal_id_for(db_session, user_id, "meet_people")
    person = _person(goal_id, user_id)
    db_session.add(person)
    await db_session.flush()

    pack = await service.get_evidence_pack(
        db_session, user_id=user_id, goal_id=goal_id, person_id=person.id
    )
    assert pack.status is EvidenceStatus.needs_context
    assert pack.facts == []


async def test_other_users_person_is_not_found(db_session):
    owner = await make_user(db_session, "owner@evidence.test")
    other = await make_user(db_session, "other@evidence.test")
    owner_goal = await goal_id_for(db_session, owner, "meet_people")
    other_goal = await goal_id_for(db_session, other, "meet_people")
    person = _person(owner_goal, owner, headline="Engineer")
    db_session.add(person)
    await db_session.flush()

    with pytest.raises(AppError) as error:
        await service.get_evidence_pack(
            db_session, user_id=other, goal_id=other_goal, person_id=person.id
        )
    assert error.value.status_code == 404


def test_build_facts_ignores_non_dict_fit_checks():
    person = Person(name="Ada", fit_breakdown=["junk", {"evidence": "  "}, {"evidence": "Rust"}])
    assert [f.text for f in build_facts(person, [])] == ["Rust"]


def test_company_facts_are_labelled_by_how_specific_they_are():
    from app.models.company import Company
    from app.outreach_evidence.company_facts import company_facts

    company = Company(
        domain="acme.test",
        sample_roles=["Platform Engineer", "SRE"],
        profile_json={
            "what_it_does": "Builds rockets.",
            "why_reach_out_now": "Closed a Series A.",
            "biggest_challenge": "Launch cadence.",
            "tech_stack": ["Python", "Postgres"],
        },
    )
    by_id = {f.id: f for f in company_facts(company)}
    assert by_id["company-now"].strength is Strength.specific
    assert by_id["company-challenge"].strength is Strength.pointer
    assert by_id["company-roles"].text == "Hiring for: Platform Engineer, SRE"
    assert by_id["company-stack"].text == "Tech stack: Python, Postgres"
    assert by_id["company-does"].strength is Strength.generic
    assert all(f.source_url == "https://acme.test" for f in by_id.values())


def test_the_matched_job_is_a_fact_with_its_posting_as_the_source():
    from app.models.company import Company
    from app.outreach_evidence.company_facts import company_facts

    posting = "https://jobs.example.test/acme/1"
    company = Company(
        domain="acme.test",
        sample_roles=[],
        matched_role_title=" Backend  Engineer ",
        matched_role_url=posting,
    )
    [fact] = company_facts(company)
    assert fact.id == "company-opening" and fact.quotable
    assert fact.text == "Open job: Backend Engineer"
    assert fact.source_url == posting

    company.matched_role_url = None
    assert company_facts(company)[0].source_url == "https://acme.test"


def test_a_company_with_nothing_researched_has_no_facts():
    from app.models.company import Company
    from app.outreach_evidence.company_facts import company_facts

    assert company_facts(Company(domain="acme.test", sample_roles=[], profile_json=None)) == []


async def test_pack_includes_the_persons_company(db_session):
    from app.models.company import Company

    user_id = await make_user(db_session, "company@evidence.test")
    goal_id = await goal_id_for(db_session, user_id)
    company = Company(
        user_id=user_id,
        goal_id=goal_id,
        domain="acme.test",
        profile_json={"why_reach_out_now": "Closed a Series A."},
    )
    db_session.add(company)
    await db_session.flush()
    person = _person(goal_id, user_id, title="Head of Engineering")
    person.company_id = company.id
    db_session.add(person)
    await db_session.flush()

    pack = await service.get_evidence_pack(
        db_session, user_id=user_id, goal_id=goal_id, person_id=person.id
    )

    assert pack.status is EvidenceStatus.ready
    assert [f.id for f in pack.facts] == ["company-now", "headline"]


def test_of_two_facts_with_the_same_text_the_stronger_is_kept():
    from app.models.company import Company

    company = Company(
        domain="acme.test",
        sample_roles=[],
        profile_json={"why_reach_out_now": "Closed a Series A."},
    )
    person = Person(name="Ada", fit_breakdown=[{"evidence": "Closed a Series A."}])
    [fact] = build_facts(person, [], company)
    assert fact.id == "company-now" and fact.strength is Strength.specific


# --- the chip on a people list --------------------------------------------------


def test_the_badge_is_the_strongest_thing_that_can_be_said_about_the_person():
    from app.outreach_evidence.badge import badge_for

    specific = PersonSource(kind="github", url="https://g.example/a", quote=GITHUB_QUOTE)
    generic = PersonSource(kind="company_page", url="https://c.example/", quote="Makes batteries")
    person = _person(uuid.uuid4(), uuid.uuid4())

    strong = badge_for(person, [specific, generic], None)
    thin = badge_for(person, [generic], None)
    nothing = badge_for(person, [], None)

    assert (strong.status, strong.strength) == (EvidenceStatus.ready, Strength.specific)
    assert (thin.status, thin.strength) == (EvidenceStatus.thin, Strength.generic)
    assert (nothing.status, nothing.strength) == (EvidenceStatus.needs_context, None)


async def test_a_batch_of_people_gets_their_badges_in_one_read(db_session):
    from app.outreach_evidence import badge

    user_id = await make_user(db_session, "badges@example.com")
    goal_id = await goal_id_for(db_session, user_id)
    rich = _person(goal_id, user_id, name="Rich")
    bare = _person(goal_id, user_id, name="Bare")
    db_session.add_all([rich, bare])
    await db_session.flush()
    db_session.add(
        PersonSource(
            user_id=user_id,
            person_id=rich.id,
            kind="github",
            url="https://g.example/r",
            quote=GITHUB_QUOTE,
        )
    )
    await db_session.commit()

    found = await badge.badges(db_session, user_id=user_id, goal_id=goal_id, people=[rich, bare])

    assert found[rich.id].status is EvidenceStatus.ready
    assert found[bare.id].status is EvidenceStatus.needs_context
