"""A meet people search end to end: the route, the job against a fake
sourcing (httpx.MockTransport), widening, the checks, scoring, emails, and
who may read what. Real test database, the queue replaced by a fake."""

from __future__ import annotations

from collections import Counter

import pytest
from sqlalchemy import select, update

from app.core.errors import AppError
from app.core.llm.base import LLMInvalidResponseError
from app.db import people as people_db
from app.goals import dispatch
from app.journeys.meet_people import service as meet_service
from app.models.do_not_contact import DoNotContact
from app.models.person import Person
from app.models.pipeline_run import PipelineRun
from app.pipelines.meet_people.jobs import find_people as job_module
from app.pipelines.meet_people.models.meet_people import PersonSource
from app.schemas.people import PersonOutcomeValue
from app.services import person_outcomes
from app.services.connectors import enrichment, enrichment_budget
from app.services.connectors.contact_match import ContactMatch
from tests.career_arc_builders import FakeRedis
from tests.helpers import make_user
from tests.meet_people.fakes import (
    FIVE,
    FakeModel,
    FakeSourcing,
    listing,
    meet_goal,
    person,
    team_person,
    use_model,
    use_sessions,
    use_sourcing,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
def queue(monkeypatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(dispatch, "get_arq_pool", lambda: fake)
    return fake


@pytest.fixture
def setup(db_session, queue, monkeypatch):
    use_sessions(monkeypatch, db_session)
    model = FakeModel()
    use_model(monkeypatch, model)
    lookups: list[str] = []

    async def no_credentials(db, *, user_id):
        return {}

    monkeypatch.setattr(enrichment, "resolve_credentials", no_credentials)
    return model, lookups


async def _last_run(db_session) -> PipelineRun:
    query = select(PipelineRun).order_by(PipelineRun.created_at.desc())
    return (await db_session.execute(query)).scalars().first()


async def _run(db_session, monkeypatch, fake: FakeSourcing, email: str, intent=None):
    use_sourcing(monkeypatch, fake)
    user_id = await make_user(db_session, email)
    goal = await meet_goal(db_session, user_id, intent)
    started = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)
    await job_module.find_people_job({}, str(started.run_id), str(user_id), str(goal.id))
    result = await meet_service.get_run(
        db_session, user_id=user_id, goal_id=goal.id, run_id=started.run_id
    )
    return user_id, goal, result


async def test_a_run_started_by_the_goal_alone_uses_the_goals_words(db_session, setup, monkeypatch):
    from app.goals import runs as goal_runs

    fake = FakeSourcing()
    use_sourcing(monkeypatch, fake)
    user_id = await make_user(db_session, "meet-bare@example.com")
    goal = await meet_goal(db_session, user_id)
    # What onboarding and the goal runs route do: no params.
    run = await goal_runs.start_goal_run(
        db_session, user_id=user_id, goal_id=goal.id, kind="meet_people_find"
    )

    await job_module.find_people_job({}, str(run.id), str(user_id), str(goal.id))

    result = await meet_service.get_run(db_session, user_id=user_id, goal_id=goal.id, run_id=run.id)
    assert result.status == "completed" and len(result.people) == 5
    assert fake.sent[0]["who"] == "Product managers at fintech startups"


async def test_a_finished_run_carries_checked_refine_options(db_session, setup, monkeypatch):
    model, _ = setup
    model.options = [
        {
            "label": "Same people in Berlin",
            "who": "Product managers at fintech startups",
            "where": ["Berlin"],
        },
        {"label": "Senior only", "who": "Heads of product at fintech startups", "where": []},
        {"label": "", "who": "No label", "where": []},
    ]
    fake = FakeSourcing()

    _, _, result = await _run(db_session, monkeypatch, fake, "meet-refine@example.com")

    assert [o.label for o in result.refine_options] == ["Same people in Berlin", "Senior only"]
    assert result.refine_options[0].where == ["Berlin"]


async def test_a_run_without_a_model_still_finishes_with_no_refine_options(
    db_session, setup, monkeypatch
):
    model, _ = setup
    model.error = LLMInvalidResponseError("bad")
    fake = FakeSourcing()

    _, _, result = await _run(db_session, monkeypatch, fake, "meet-norefine@example.com")

    assert result.status == "completed" and result.refine_options == []


async def test_starting_twice_returns_the_same_run(db_session, setup):
    user_id = await make_user(db_session, "meet-twice@example.com")
    goal = await meet_goal(db_session, user_id)

    first = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)
    again = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)

    assert first.run_id == again.run_id and first.status == "pending"


async def test_another_journeys_goal_is_not_found(db_session, setup):
    from tests.goal_helpers import goal_for

    user_id = await make_user(db_session, "meet-wrong@example.com")
    job_goal = await goal_for(db_session, user_id, "job_seeker")

    with pytest.raises(AppError) as error:
        await meet_service.start_run(db_session, user_id=user_id, goal_id=job_goal.id)

    assert (error.value.status_code, error.value.code) == (404, "goal_not_found")


async def test_enough_people_in_round_0_means_no_widening(db_session, setup, monkeypatch):
    fake = FakeSourcing()

    user_id, goal, result = await _run(db_session, monkeypatch, fake, "meet-enough@example.com")

    assert result.status == "completed"
    assert [b["round"] for b in fake.sent] == [0]
    assert len(result.people) == 5 and result.counts.kept == 5
    assert result.counts.olostep_credits == 98 and result.counts.searched == 6
    sent = fake.sent[0]
    assert sent["request_id"] == f"{result.run_id}:0" and "plan" not in sent
    assert "meet-enough" not in str(sent) and "user_id" not in sent
    ayesha = next(p for p in result.people if p.name == "Ayesha Khan")
    assert (
        ayesha.sources[0].url == "https://lu.ma/ayesha" and "Ayesha Khan" in ayesha.sources[0].quote
    )
    assert ayesha.fit == 100 and ayesha.why
    assert [c.criterion for c in ayesha.fit_breakdown] == ["role", "field", "place", "subject"]
    assert result.widen_prompts == []


async def test_no_wider_round_when_it_would_repeat_the_same_searches(
    db_session, setup, monkeypatch
):
    from tests.meet_people.fakes import PLAN

    narrow = {**PLAN, "places": [], "role_synonyms": []}
    fake = FakeSourcing({0: {"people": FIVE[:2], "plan": narrow}})

    _, _, result = await _run(db_session, monkeypatch, fake, "meet-norepeat@example.com")

    assert [b["round"] for b in fake.sent] == [0]
    assert result.counts.rounds == 1 and len(result.people) == 2


async def test_synonyms_alone_go_straight_to_round_2(db_session, setup, monkeypatch):
    from tests.meet_people.fakes import PLAN

    plan = {**PLAN, "places": []}
    fake = FakeSourcing(
        {
            0: {
                "people": FIVE[:2],
                "plan": plan,
                "notes": ["No person passed the checks in this round."],
            },
            2: {"people": FIVE[2:], "plan": plan},
        }
    )

    _, _, result = await _run(db_session, monkeypatch, fake, "meet-synonyms@example.com")

    assert [b["round"] for b in fake.sent] == [0, 2]
    assert len(result.people) == 5
    assert "No person passed the checks in this round." not in result.notes


async def test_too_few_widens_twice_then_says_so(db_session, setup, monkeypatch):
    fake = FakeSourcing({0: {"people": FIVE[:2]}, 1: {"people": []}, 2: {"people": []}})

    _, _, result = await _run(db_session, monkeypatch, fake, "meet-few@example.com")

    assert [b["round"] for b in fake.sent] == [0, 1, 2]
    assert fake.sent[1]["plan"]["roles"] == ["Product Manager"]
    assert [b["request_id"].rsplit(":", 1)[1] for b in fake.sent] == ["0", "1", "2"]
    assert result.status == "completed" and len(result.people) == 2
    assert any(n.startswith("We found 2 people") for n in result.notes)
    assert result.widen_prompts == ["Which companies?", "Any city in Pakistan?"]
    assert result.counts.rounds == 3 and result.counts.olostep_credits == 3 * 98


async def test_a_vague_goal_needs_detail_and_does_not_widen(db_session, setup, monkeypatch):
    plan = {"too_vague": True, "widen_prompts": ["What field?"]}
    vague = {"people": [], "needs_detail": True, "plan": plan}
    fake = FakeSourcing({0: vague})

    _, _, result = await _run(db_session, monkeypatch, fake, "meet-vague@example.com")

    assert len(fake.sent) == 1 and result.needs_detail
    assert result.widen_prompts == ["What field?"]
    assert not any(n.startswith("We found") for n in result.notes)


async def test_a_failed_search_fails_the_run(db_session, setup, monkeypatch):
    failed = {"status": "failed", "error": {"code": "deadline_exceeded", "message": "Too slow."}}
    fake = FakeSourcing({0: failed})

    with pytest.raises(AppError):
        await _run(db_session, monkeypatch, fake, "meet-failed@example.com")

    run = await _last_run(db_session)
    assert (run.status, run.error_code, run.error) == (
        "failed",
        "people_search_failed",
        "Too slow.",
    )


async def test_unreachable_sourcing_fails_with_a_plain_message(db_session, setup, monkeypatch):
    fake = FakeSourcing({0: {"people": FIVE, "status": "running"}}, fail_gets=99)

    with pytest.raises(AppError):
        await _run(db_session, monkeypatch, fake, "meet-down@example.com")

    run = await _last_run(db_session)
    assert (run.status, run.error_code) == ("failed", "people_search_unavailable")
    assert "sourcing" not in (run.error or "").lower()


WEB_DOWN = "Web search did not answer this time."


async def test_a_web_search_that_never_answered_fails_instead_of_finding_nobody(
    db_session, setup, monkeypatch
):
    fake = FakeSourcing({0: {"people": [], "notes": [WEB_DOWN]}})

    with pytest.raises(AppError):
        await _run(db_session, monkeypatch, fake, "meet-webdown@example.com")

    run = await _last_run(db_session)
    assert (run.status, run.error_code) == ("failed", "people_search_web_down")
    assert "not available" in (run.error or "")


async def test_people_from_another_source_keep_the_run_when_the_web_was_down(
    db_session, setup, monkeypatch
):
    fake = FakeSourcing({0: {"people": FIVE, "notes": [WEB_DOWN]}})

    _, _, result = await _run(db_session, monkeypatch, fake, "meet-partial@example.com")

    assert result.status == "completed" and len(result.people) == len(FIVE)


async def test_a_retried_job_reuses_the_sourcing_search(db_session, setup, monkeypatch):
    fake = FakeSourcing({0: {"people": FIVE, "status": "running"}}, fail_gets=99)
    with pytest.raises(AppError):
        await _run(db_session, monkeypatch, fake, "meet-restart@example.com")
    run = await _last_run(db_session)
    # The worker died; the run is offered again.
    await db_session.execute(
        update(PipelineRun).where(PipelineRun.id == run.id).values(status="pending")
    )
    await db_session.commit()
    [search] = fake.searches.values()
    search["status"] = "completed"
    fake.fail_gets = 0

    await job_module.find_people_job({}, str(run.id), str(run.user_id), str(run.goal_id))

    assert len(fake.sent) == 2 and fake.sent[0]["request_id"] == fake.sent[1]["request_id"]
    assert len(fake.searches) == 1


async def test_team_pages_add_people_merge_repeats_and_count_empty_pages(
    db_session, setup, monkeypatch
):
    companies = [
        {"domain": "sadapay.pk", "name": "SadaPay", "source_url": "https://sadapay.pk/team"},
        {"domain": "empty.io", "name": "Empty", "source_url": "https://empty.io/team"},
    ]
    listings = {
        "sadapay.pk": listing(
            "sadapay.pk",
            [
                team_person("Bilal Ahmed", page="https://sadapay.pk/team"),
                team_person("Zara Iqbal", page="https://sadapay.pk/team"),
                team_person("Omar Shah", title="Accountant"),
            ],
        )
    }
    fake = FakeSourcing({0: {"people": FIVE, "companies": companies}}, listings)

    _, _, result = await _run(db_session, monkeypatch, fake, "meet-team@example.com")

    assert fake.read_domains == ["sadapay.pk", "empty.io"]
    names = {p.name for p in result.people}
    assert "Zara Iqbal" in names and "Omar Shah" not in names
    bilal = next(p for p in result.people if p.name == "Bilal Ahmed")
    assert {s.url for s in bilal.sources} == {"https://lu.ma/bilal", "https://sadapay.pk/team"}
    assert result.counts.team_pages_empty == 1
    assert result.counts.removed["duplicate"] == 1
    assert result.counts.removed["role_does_not_fit"] == 1
    assert "We could not read people from 1 company website." in result.notes


async def test_dismissed_contacted_and_never_contact_people_are_removed(
    db_session, setup, monkeypatch
):
    fake = FakeSourcing()
    user_id, goal, first = await _run(db_session, monkeypatch, fake, "meet-again@example.com")
    ayesha = next(p for p in first.people if p.name == "Ayesha Khan")
    bilal = next(p for p in first.people if p.name == "Bilal Ahmed")
    await person_outcomes.set_outcome(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        person_id=ayesha.id,
        outcome=PersonOutcomeValue.wrong_person,
    )
    await db_session.execute(update(Person).where(Person.id == bilal.id).values(stage="contacted"))
    db_session.add(DoNotContact(user_id=user_id, kind="domain", value="newco.io"))
    await db_session.commit()
    fake.rounds = {0: {"people": [*FIVE, person("New Person", "NewCo", "newco.io")]}}

    second = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)
    await job_module.find_people_job({}, str(second.run_id), str(user_id), str(goal.id))
    result = await meet_service.get_run(
        db_session, user_id=user_id, goal_id=goal.id, run_id=second.run_id
    )

    # Their organizations are known, so sourcing is not asked to skip by name:
    # that would also drop a namesake elsewhere. The checks here remove them.
    assert fake.sent[-1]["skip_names"] == []
    # People from the earlier search are found again, stored once per goal.
    assert {p.name for p in result.people} == {"Sara Malik", "Usman Tariq", "Hina Raza"}
    assert not any(p.is_new for p in result.people) and result.no_new_people
    assert result.counts.removed["dismissed"] == 1
    assert result.counts.removed["already_saved"] == 1
    assert result.counts.removed["do_not_contact"] == 1
    assert "1 person you turned down was left out." in result.notes
    stored = (await db_session.execute(select(Person).where(Person.user_id == user_id))).all()
    assert len(stored) == 5


async def test_bad_scores_fall_back_to_code_scoring(db_session, setup, monkeypatch):
    model, _ = setup
    model.error = LLMInvalidResponseError("not JSON")

    _, _, result = await _run(db_session, monkeypatch, FakeSourcing(), "meet-fallback@example.com")

    assert len(result.people) == 5
    # Role match 50, field not stated 8, place Karachi 25, reason not found 8: 91 of 130.
    assert all(p.fit == 70 for p in result.people)
    assert all(p.name in (p.why or "") for p in result.people)
    assert any("ranked by their titles" in n for n in result.notes)


async def test_low_fits_are_dropped(db_session, setup, monkeypatch):
    model, _ = setup
    model.checks = {"Hina Raza": {"role": "no", "subject": "no"}}

    _, _, result = await _run(db_session, monkeypatch, FakeSourcing(), "meet-lowfit@example.com")

    assert "Hina Raza" not in {p.name for p in result.people}
    assert result.counts.removed["low_fit"] == 1
    assert "1 person was left out because they were a weak match." in result.notes


async def test_emails_for_the_top_five_and_the_opt_out(db_session, setup, monkeypatch):
    people = [*FIVE, person("Sixth Person", "Six", "six.io")]
    asked: list[str] = []
    spent: list[int] = []

    async def credentials(db, *, user_id):
        return {"hunter": "key"}

    async def lookup(credentials, *, name, organization_name, domain, before_lookup, raise_opt_out):
        assert raise_opt_out
        await before_lookup()
        asked.append(name)
        if name == "Bilal Ahmed":
            raise enrichment.ContactOptedOut("hunter")
        return ContactMatch(
            email=f"{name.split()[0].lower()}@{domain}", linkedin_url=None
        ), "hunter"

    async def spend(db, *, user_id):
        spent.append(1)

    monkeypatch.setattr(enrichment, "resolve_credentials", credentials)
    monkeypatch.setattr(enrichment, "waterfall", lookup)
    monkeypatch.setattr(enrichment_budget, "spend_lookup", spend)

    _, _, result = await _run(
        db_session, monkeypatch, FakeSourcing({0: {"people": people}}), "meet-emails@example.com"
    )

    assert sorted(asked) == sorted(p["name"] for p in FIVE)
    assert len(spent) == 5
    names = {p.name for p in result.people}
    assert "Bilal Ahmed" not in names and result.counts.removed["opted_out"] == 1
    ayesha = next(p for p in result.people if p.name == "Ayesha Khan")
    assert (ayesha.email, ayesha.email_provider) == ("ayesha@payfast.pk", "hunter")


async def test_no_connected_account_leaves_a_note(db_session, setup, monkeypatch):
    _, _, result = await _run(db_session, monkeypatch, FakeSourcing(), "meet-noacct@example.com")

    assert any("Connect Hunter or Apollo" in n for n in result.notes)
    assert all(p.email is None for p in result.people)


async def test_the_monthly_cap_stops_lookups(db_session, setup, monkeypatch):
    asked: list[str] = []

    async def credentials(db, *, user_id):
        return {"hunter": "key"}

    async def lookup(credentials, *, name, organization_name, domain, before_lookup, raise_opt_out):
        await before_lookup()
        asked.append(name)
        return None, None

    async def capped(db, *, user_id):
        raise AppError("enrichment_cap_reached", "cap", status_code=429)

    monkeypatch.setattr(enrichment, "resolve_credentials", credentials)
    monkeypatch.setattr(enrichment, "waterfall", lookup)
    monkeypatch.setattr(enrichment_budget, "spend_lookup", capped)

    _, _, result = await _run(db_session, monkeypatch, FakeSourcing(), "meet-cap@example.com")

    assert asked == [] and len(result.people) == 5
    assert any("this month's contact lookups" in n for n in result.notes)


async def test_another_user_never_reads_the_run_or_its_people(db_session, setup, monkeypatch):
    owner, goal, result = await _run(db_session, monkeypatch, FakeSourcing(), "meet-a@example.com")
    other = await make_user(db_session, "meet-b@example.com")

    with pytest.raises(AppError) as error:
        await meet_service.get_run(db_session, user_id=other, goal_id=goal.id, run_id=result.run_id)

    assert error.value.status_code == 404
    query = select(PersonSource).where(PersonSource.user_id == other)
    sources = (await db_session.execute(query)).all()
    assert sources == []


async def test_job_seeker_lists_never_show_meet_people(db_session, setup, monkeypatch):
    from tests.goal_helpers import goal_for

    user_id, goal, _ = await _run(db_session, monkeypatch, FakeSourcing(), "meet-list@example.com")
    job_goal = await goal_for(db_session, user_id, "job_seeker")

    for goal_id in (goal.id, job_goal.id):
        rows, total = await people_db.list_people(
            db_session, user_id=user_id, goal_id=goal_id, stage=None, page=1, page_size=50
        )
        assert rows == [] and total == 0
    query = select(Person).where(Person.user_id == user_id)
    stored = (await db_session.execute(query)).scalars().all()
    assert len(stored) == 5 and all(p.company_id is None for p in stored)
    assert Counter(p.role_category for p in stored) == {"other": 5}


async def test_marking_a_meet_person_wrong_needs_no_company(db_session, setup, monkeypatch):
    user_id, goal, result = await _run(
        db_session, monkeypatch, FakeSourcing(), "meet-out@example.com"
    )

    updated = await person_outcomes.set_outcome(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        person_id=result.people[0].id,
        outcome=PersonOutcomeValue.wrong_person,
    )

    assert updated.outcome == "wrong_person"
