"""Meet people quality: team pages sourcing already read, one note for the
run's team pages, plain notes for who was left out, an explainable fit,
stale runs, progress, early results, every search's people kept, and Find
more. Sourcing is a fake over httpx.MockTransport; the database is real."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.core import arq_pool
from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.jobs.timeouts import STALE_RUN_AFTER
from app.journeys.meet_people import service as meet_service
from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.models.person import Person
from app.pipelines.meet_people.db import meet_people as meet_db
from app.pipelines.meet_people.graph import score as score_node
from app.pipelines.meet_people.graph.save import removed_notes, team_page_notes
from app.pipelines.meet_people.jobs import find_people as job_module
from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.schemas.sourcing import (
    SourcingFoundPerson,
    SourcingPersonSource,
    SourcingPlan,
)
from app.pipelines.meet_people.services import preview, runs, scoring
from app.pipelines.meet_people.services.common_ground import ProfileFacts
from app.pipelines.meet_people.services.scoring import Check, Score, Scores
from app.schemas.people import PersonOutcomeValue
from app.services import person_outcomes
from tests.career_arc_builders import FakeRedis
from tests.helpers import make_user
from tests.meet_people.fakes import (
    FIVE,
    PLAN,
    FakeSourcing,
    meet_goal,
    person,
    use_sourcing,
)
from tests.meet_people.test_runs import _run, queue, setup  # noqa: F401

pytestmark = pytest.mark.asyncio

FINTECH_KARACHI = MeetPeopleIntent(who="Product managers at fintech startups", where=["Karachi"])
FINTECH_PLAN = SourcingPlan(
    roles=["Product Manager"], topics=["fintech"], places=["Karachi", "Pakistan"]
)


def candidate(name: str, quote: str, **values) -> Candidate:
    return Candidate(
        name=name,
        sources=[
            SourcingPersonSource(
                url=values.pop("url", "https://example.com/p"),
                kind=values.pop("kind", "article"),
                quote=quote,
            )
        ],
        **values,
    )


class Answers:
    """A scoring model that gives the checks it is told, per person number."""

    def __init__(self, *scores: Score) -> None:
        self.scores = list(scores)
        self.prompts: list[str] = []

    async def generate_structured(self, prompt: str, schema):
        self.prompts.append(prompt)
        return Scores(people=self.scores)


def checks(role=("unknown", "not stated"), field=("unknown", "not stated"), place=None, n=1):
    place = place or ("unknown", "not stated")
    return Score(
        n=n,
        role=Check(result=role[0], evidence=role[1]),
        field=Check(result=field[0], evidence=field[1]),
        place=Check(result=place[0], evidence=place[1]),
        why="",
    )


# --- explainable fit (A3) -----------------------------------------------------------


async def test_a_mentor_with_no_place_and_no_field_is_a_good_match_below_a_full_one():
    # An ADPList mentor, for "product managers at fintech startups, Karachi".
    mentor = candidate(
        "James Nicholls",
        "James Nicholls (Lead Product Manager)",
        title="Lead Product Manager",
        url="https://adplist.org/mentors/james-nicholls",
    )
    hina = candidate(
        "Hina Raza",
        "Hina Raza, Head of Product at SadaPay, a Karachi fintech.",
        title="Head of Product",
        org="SadaPay",
        place="Karachi",
    )
    # People are numbered best first by code's own checks, so Hina is 1.
    model = Answers(
        checks(role=("match", "Head of Product"), field=("match", "fintech"),
               place=("match", "Karachi"), n=1),
        checks(role=("match", "Lead Product Manager"), n=2),
    )  # fmt: skip
    removed: Counter[str] = Counter()

    kept = await scoring.score(model, FINTECH_KARACHI, [mentor, hina], FINTECH_PLAN, removed, [])

    assert kept == [hina, mentor] and removed["low_fit"] == 0
    assert mentor.fit == 66  # role match 50 + field unknown 8 + place unknown 8
    assert [(c.criterion, c.result, c.points) for c in mentor.fit_breakdown] == [
        ("role", "match", 50),
        ("field", "unknown", 8),
        ("place", "unknown", 8),
    ]


async def test_a_karachi_fintech_head_of_product_is_a_strong_match():
    hina = candidate(
        "Hina Raza",
        "Hina Raza, Head of Product at SadaPay, a Karachi fintech.",
        title="Head of Product",
        org="SadaPay",
        place="Karachi",
        kind="company_site",
    )
    model = Answers(
        checks(role=("match", "Head of Product"), field=("match", "fintech"),
               place=("match", "Karachi"))
    )  # fmt: skip

    kept = await scoring.score(model, FINTECH_KARACHI, [hina], FINTECH_PLAN, Counter(), [])

    assert kept == [hina] and hina.fit is not None and hina.fit >= 90
    # Code's own checks reach the same answer without the model.
    assert scoring.code_fit(hina, FINTECH_KARACHI, FINTECH_PLAN) >= 90


async def test_an_active_github_maintainer_passes_on_their_repositories():
    intent = MeetPeopleIntent(who="Open source maintainers", where=["Berlin"])
    plan = SourcingPlan(roles=["Maintainer"], topics=["Rust"], places=["Berlin"])
    anna = candidate(
        "Anna Tester",
        "Anna Tester. Rust compiler contributor. Repositories: ferris-db (Rust, 1.2k stars).",
        org="ferrous",
        place="Berlin",
        kind="github",
        found_by=["github"],
        context="Bio: Rust compiler contributor.\nRepositories:\n"
        "- ferris-db (Rust, 1.2k stars): A fast embedded database.",
    )
    model = Answers(
        checks(role=("match", "ferris-db (Rust, 1.2k stars)"), field=("match", "Rust"),
               place=("match", "Berlin"))
    )  # fmt: skip

    kept = await scoring.score(model, intent, [anna], plan, Counter(), [])

    assert kept == [anna] and anna.fit == 100
    prompt = model.prompts[0]
    assert "REPOSITORIES: Bio: Rust compiler contributor." in prompt
    assert "WHERE: Berlin" in prompt and "TOPICS: Rust" in prompt
    # Without the model: a 1.2k star repository in the wanted area is a role match.
    assert scoring.code_fit(anna, intent, plan) == 100


async def test_a_maintainer_with_no_title_passes_with_only_the_role_asked_for():
    intent = MeetPeopleIntent(who="Open source maintainers")
    plan = SourcingPlan(roles=["Open source maintainer"])
    dev = candidate(
        "Ravi Dev",
        "Ravi Dev. Repositories: tinyhttp (Go, 350 stars).",
        kind="github",
        found_by=["github"],
        context="Repositories:\n- tinyhttp (Go, 350 stars): A small HTTP router.",
    )
    small = candidate(
        "Sam Small",
        "Sam Small. Repositories: notes (Go, 3 stars).",
        kind="github",
        found_by=["github"],
        context="Repositories:\n- notes (Go, 3 stars): Open source maintainer notes.",
    )

    kept = await scoring.score(None, intent, [dev, small], plan, Counter(), [])

    assert dev in kept and dev.fit == 100
    # A small project is only a partial role: 50, below the cutoff, but not nothing.
    assert small.fit == 50


async def test_when_nobody_reaches_60_the_closest_role_matches_stay_with_a_note():
    intent = MeetPeopleIntent(who="Open source maintainers")
    plan = SourcingPlan(roles=["Open source maintainer"])
    people = [
        candidate(
            f"Dev Number{n}",
            f"Dev Number{n}. Repositories: lib{n} (Go, {n} stars).",
            kind="github",
            found_by=["github"],
            context=f"Repositories:\n- lib{n} (Go, {n} stars): Open source maintainer tools.",
        )
        for n in range(1, 8)
    ]
    stranger = candidate("Some Stranger", "Some Stranger spoke at a meetup.")
    removed: Counter[str] = Counter()
    notes: list[str] = []

    kept = await scoring.score(None, intent, [*people, stranger], plan, removed, notes)

    assert len(kept) == 5 and all(p.fit == 50 for p in kept)
    assert scoring.CLOSEST_NOTE in notes
    # Two more weak role matches and one unknown were not kept.
    assert removed["low_fit"] == 3


async def test_a_check_the_user_gave_nothing_for_shares_its_points():
    intent = MeetPeopleIntent(who="Product managers")
    person_ = candidate("Ayesha Khan", "Ayesha Khan, Product Manager.", title="Product Manager")
    model = Answers(checks(role=("match", "Product Manager")))

    await scoring.score(model, intent, [person_], FINTECH_PLAN, Counter(), [])

    # No place named: role and field share 100 as 50 to 25.
    assert [(c.criterion, c.points) for c in person_.fit_breakdown] == [
        ("role", 67),
        ("field", 11),
    ]
    assert person_.fit == 77


async def test_evidence_the_person_does_not_have_does_not_count():
    person_ = candidate("Ayesha Khan", "Ayesha Khan, Product Manager.", title="Product Manager")
    model = Answers(
        checks(role=("match", "Product Manager"), field=("match", "fintech payments"),
               place=("match", "Lahore"))
    )  # fmt: skip

    await scoring.score(model, FINTECH_KARACHI, [person_], FINTECH_PLAN, Counter(), [])

    results = {c.criterion: (c.result, c.evidence) for c in person_.fit_breakdown}
    assert results["field"] == ("unknown", "not stated")
    assert results["place"] == ("unknown", "not stated")


async def test_the_best_25_by_code_are_scored_not_the_first_25():
    weak = [candidate(f"Weak Person{n}", f"Weak Person{n} spoke.") for n in range(10)]
    strong = [
        candidate(f"Strong Person{n}", f"Strong Person{n}, fintech PM in Karachi.",
                  title="Product Manager", place="Karachi")
        for n in range(20)
    ]  # fmt: skip
    removed: Counter[str] = Counter()

    await scoring.score(None, FINTECH_KARACHI, weak + strong, FINTECH_PLAN, removed, [])

    assert removed["over_limit"] == 5
    assert all(p.fit is not None for p in strong)
    assert sum(1 for p in weak if p.fit is None) == 5


# --- plain notes (A1, A2) -----------------------------------------------------------


def test_team_page_notes_are_one_line_each_with_the_right_plural():
    assert team_page_notes(0, 0) == []
    assert team_page_notes(1, 1) == [
        "We could not read people from 1 company website.",
        "1 company website could not be reached this time.",
    ]
    assert team_page_notes(4, 2) == [
        "We could not read people from 4 company websites.",
        "2 company websites could not be reached this time.",
    ]


def test_removed_notes_are_plain_at_most_three_and_skip_zero():
    removed = {"role_does_not_fit": 4, "low_fit": 0, "already_saved": 2, "dismissed": 1,
               "name_not_on_page": 9}  # fmt: skip

    notes = removed_notes(removed)

    assert notes == [
        "4 people were left out because their job title did not match what you asked for.",
        "2 people were already in your list.",
        "1 person you turned down was left out.",
    ]
    assert not any("_" in n for n in notes)
    assert len(removed_notes(removed | {"low_fit": 3})) == 3


async def test_team_pages_sourcing_read_are_not_read_again(db_session, setup, monkeypatch):  # noqa: F811
    companies = [
        {"domain": "sadapay.pk", "name": "SadaPay", "source_url": "https://sadapay.pk/team",
         "team_page_read": True},
        {"domain": "nayapay.com", "name": "NayaPay", "source_url": "https://nayapay.com/team"},
    ]  # fmt: skip
    fake = FakeSourcing({0: {"people": FIVE, "companies": companies}})

    await _run(db_session, monkeypatch, fake, "meet-readalready@example.com")

    assert fake.read_domains == ["nayapay.com"]


async def test_empty_team_pages_are_totalled_into_one_note(db_session, setup, monkeypatch):  # noqa: F811
    def round_(n: int) -> dict:
        domain = f"empty{n}.io"
        company = {"domain": domain, "name": domain, "source_url": f"https://{domain}/team"}
        return {"people": FIVE[:1] if n == 0 else [], "companies": [company]}

    fake = FakeSourcing({0: round_(0), 1: round_(1), 2: round_(2)})

    _, _, result = await _run(db_session, monkeypatch, fake, "meet-teamtotal@example.com")

    assert result.counts.rounds == 3 and result.counts.team_pages_empty == 3
    team_notes = [n for n in result.notes if "company website" in n]
    assert team_notes == ["We could not read people from 3 company websites."]


# --- stale runs (A4) ----------------------------------------------------------------


async def test_a_run_killed_by_a_restart_is_swept_and_no_longer_blocks(db_session, setup):  # noqa: F811
    assert STALE_RUN_AFTER["meet_people_find"] == STALE_RUN_AFTER["founder_customers"]
    user_id = await make_user(db_session, "meet-stale@example.com")
    goal = await meet_goal(db_session, user_id)
    stuck = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)
    later = datetime.now(UTC) + STALE_RUN_AFTER["meet_people_find"] + timedelta(minutes=1)

    swept = await pipeline_run_db.fail_stale_runs(
        db_session,
        kind="meet_people_find",
        older_than=later - STALE_RUN_AFTER["meet_people_find"],
        error="stopped",
        error_code="run_expired",
    )
    again = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)

    assert swept == 1 and again.run_id != stuck.run_id and again.status == "pending"


# --- progress (A5) ------------------------------------------------------------------


async def test_sourcings_progress_is_kept_and_read_with_the_run(db_session, setup, monkeypatch):  # noqa: F811
    redis = FakeRedis()
    monkeypatch.setattr(arq_pool, "get_arq_pool", lambda: redis)
    steps = [
        {"stage": "plan", "state": "started", "label": "Planning the search"},
        {"stage": "plan", "state": "done", "label": "Planning the search", "detail": "6 searches"},
        {"stage": "pages", "state": "done", "label": "Reading pages",
         "detail": "7 people named", "at": "2026-12-16T09:00:00Z"},
    ]  # fmt: skip
    fake = FakeSourcing({0: {"people": FIVE, "progress": steps}})
    use_sourcing(monkeypatch, fake)
    user_id = await make_user(db_session, "meet-progress@example.com")
    goal = await meet_goal(db_session, user_id)
    started = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)

    await job_module.find_people_job(
        {"redis": redis}, str(started.run_id), str(user_id), str(goal.id)
    )

    result = await meet_service.get_run(
        db_session, user_id=user_id, goal_id=goal.id, run_id=started.run_id
    )
    assert [(s.stage, s.state, s.detail) for s in result.progress] == [
        ("plan", "done", "6 searches"),
        ("pages", "done", "7 people named"),
    ]
    assert f"meet-people:progress:{started.run_id}" in redis.values


async def test_no_progress_reads_as_an_empty_list(db_session, setup, monkeypatch):  # noqa: F811
    monkeypatch.setattr(arq_pool, "get_arq_pool", lambda: FakeRedis())

    _, _, result = await _run(db_session, monkeypatch, FakeSourcing(), "meet-noprog@example.com")

    assert result.progress == []


# --- early results (A6) -------------------------------------------------------------


async def test_people_are_saved_before_scoring_without_a_fit(db_session, setup, monkeypatch):  # noqa: F811
    model, _ = setup
    model.checks = {"Hina Raza": {"role": "no", "subject": "no"}}
    seen: list[list[tuple[str, int | None]]] = []
    real_score = score_node.scoring.score

    async def spy(llm, intent, people, plan, removed, notes, **options):
        rows = (await db_session.execute(select(Person.name, Person.fit_score))).all()
        seen.append(sorted((r[0], r[1]) for r in rows))
        return await real_score(llm, intent, people, plan, removed, notes, **options)

    monkeypatch.setattr(score_node.scoring, "score", spy)

    user_id, _, result = await _run(
        db_session, monkeypatch, FakeSourcing(), "meet-early@example.com"
    )

    assert seen == [sorted((p["name"], None) for p in FIVE)]
    stored = (await db_session.execute(select(Person.name).where(Person.user_id == user_id))).all()
    # The weak match's early row is gone once the real list is saved.
    assert sorted(r[0] for r in stored) == sorted(p.name for p in result.people)
    assert "Hina Raza" not in {r[0] for r in stored}


async def test_the_final_save_never_touches_other_runs_or_acted_on_people(db_session, setup):  # noqa: F811
    user_id = await make_user(db_session, "meet-previews@example.com")
    goal = await meet_goal(db_session, user_id)
    this_run = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)
    other_user = await make_user(db_session, "meet-previews-b@example.com")
    other_goal = await meet_goal(db_session, other_user)
    other = await meet_service.start_run(db_session, user_id=other_user, goal_id=other_goal.id)

    def preview(name: str) -> Candidate:
        found = person(name)
        return Candidate.model_validate({k: v for k, v in found.items() if k != "sources"})

    await meet_db.save_preview(
        db_session, user_id=user_id, goal_id=goal.id, run_id=this_run.run_id,
        people=[preview("Gone Person"), preview("Acted Person")],
    )  # fmt: skip
    await meet_db.save_preview(
        db_session, user_id=other_user, goal_id=other_goal.id, run_id=other.run_id,
        people=[preview("Gone Person")],
    )  # fmt: skip
    await db_session.execute(
        update(Person).where(Person.name == "Acted Person").values(stage="contacted")
    )

    await meet_db.save_run(
        db_session, user_id=user_id, goal_id=goal.id, run_id=this_run.run_id, people=[],
        plan=None, counts={}, notes=[],
    )  # fmt: skip

    left = (await db_session.execute(select(Person.user_id, Person.name))).all()
    assert sorted((u == user_id, n) for u, n in left) == [
        (False, "Gone Person"),
        (True, "Acted Person"),
    ]


# --- every search's people (A7) -----------------------------------------------------


async def test_the_goals_people_come_by_search_with_people_in_progress_first(
    db_session,
    setup,  # noqa: F811
    monkeypatch,
):
    fake = FakeSourcing()
    user_id, goal, first = await _run(db_session, monkeypatch, fake, "meet-groups@example.com")
    ayesha = next(p for p in first.people if p.name == "Ayesha Khan")
    await person_outcomes.set_outcome(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        person_id=ayesha.id,
        outcome=PersonOutcomeValue.no_reply,
    )
    # The goal's words change; the new search finds one known and two new people.
    fake.rounds = {
        0: {"people": [FIVE[2], person("Zara Iqbal", "Abhi", "abhi.com.pk"),
                       person("Omar Shah", "Tag", "tag.co")]}
    }  # fmt: skip
    new_words = MeetPeopleIntent(who="Fintech founders", where=["Karachi"])
    second = await runs.start_run(db_session, user_id=user_id, goal_id=goal.id, intent=new_words)
    await job_module.find_people_job({}, str(second.id), str(user_id), str(goal.id))

    grouped = await meet_service.get_goal_people(db_session, user_id=user_id, goal_id=goal.id)

    assert grouped.total == 7
    assert [p.name for p in grouped.in_progress] == ["Ayesha Khan"]
    assert grouped.current is not None and grouped.current.run_ids == [second.id]
    assert grouped.current.intent is not None and grouped.current.intent.who == "Fintech founders"
    assert {p.name: p.is_new for p in grouped.current.people} == {
        "Sara Malik": False,
        "Zara Iqbal": True,
        "Omar Shah": True,
    }
    [earlier] = grouped.earlier
    assert earlier.run_ids == [first.run_id]
    assert (
        earlier.intent is not None and earlier.intent.who == "Product managers at fintech startups"
    )
    assert {p.name for p in earlier.people} == {"Bilal Ahmed", "Usman Tariq", "Hina Raza"}
    latest = await meet_service.get_run(
        db_session, user_id=user_id, goal_id=goal.id, run_id=second.id
    )
    assert latest.intent is not None and latest.intent.where == ["Karachi"]
    assert latest.no_new_people is False


async def test_another_user_never_reads_the_goals_people(db_session, setup, monkeypatch):  # noqa: F811
    _, goal, _ = await _run(db_session, monkeypatch, FakeSourcing(), "meet-gp-a@example.com")
    other = await make_user(db_session, "meet-gp-b@example.com")

    with pytest.raises(AppError) as error:
        await meet_service.get_goal_people(db_session, user_id=other, goal_id=goal.id)

    assert error.value.status_code == 404


# --- Find more (A8) -----------------------------------------------------------------


async def test_find_more_goes_wider_each_time_then_says_it_cannot(db_session, setup, monkeypatch):  # noqa: F811
    wider = [person(f"Wide Person{n}", f"Wide{n}", f"wide{n}.io") for n in range(5)]
    widest = [person(f"Far Person{n}", f"Far{n}", f"far{n}.io") for n in range(5)]
    fake = FakeSourcing({0: {"people": FIVE}, 1: {"people": wider}, 2: {"people": widest}})
    user_id, goal, first = await _run(db_session, monkeypatch, fake, "meet-more@example.com")
    bilal = next(p for p in first.people if p.name == "Bilal Ahmed")
    await person_outcomes.set_outcome(
        db_session,
        user_id=user_id,
        goal_id=goal.id,
        person_id=bilal.id,
        outcome=PersonOutcomeValue.wrong_person,
    )

    more = await meet_service.start_run(
        db_session, user_id=user_id, goal_id=goal.id, find_more=True
    )
    await job_module.find_people_job({}, str(more.run_id), str(user_id), str(goal.id))
    result = await meet_service.get_run(
        db_session, user_id=user_id, goal_id=goal.id, run_id=more.run_id
    )

    sent = fake.sent[-1]
    assert sent["round"] == 1 and sent["plan"]["roles"] == PLAN["roles"]
    # Find more skips everyone already known, turned down first.
    assert sent["skip_names"][0] == "Bilal Ahmed"
    assert sorted(sent["skip_names"]) == sorted(p["name"] for p in FIVE)
    assert result.counts.rounds == 2 and len(result.people) == 5
    assert all(p.is_new for p in result.people)

    last = await meet_service.start_run(
        db_session, user_id=user_id, goal_id=goal.id, find_more=True
    )
    await job_module.find_people_job({}, str(last.run_id), str(user_id), str(goal.id))
    assert fake.sent[-1]["round"] == 2

    with pytest.raises(AppError) as error:
        await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id, find_more=True)

    assert (error.value.status_code, error.value.code) == (409, "search_as_wide_as_it_gets")
    assert error.value.message == (
        "We searched as wide as we can. Change who or where to look elsewhere."
    )
    assert len(fake.sent) == 3


async def test_find_more_with_changed_words_starts_a_fresh_search(db_session, setup, monkeypatch):  # noqa: F811
    fake = FakeSourcing()
    user_id, goal, _ = await _run(db_session, monkeypatch, fake, "meet-morenew@example.com")
    goal.intent = {**goal.intent, "who": "Fintech founders"}
    await db_session.commit()

    run = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id, find_more=True)
    await job_module.find_people_job({}, str(run.run_id), str(user_id), str(goal.id))

    assert fake.sent[-1]["round"] == 0 and "plan" not in fake.sent[-1]


async def test_a_run_that_finds_nobody_new_says_so(db_session, setup, monkeypatch):  # noqa: F811
    fake = FakeSourcing()
    user_id, goal, _ = await _run(db_session, monkeypatch, fake, "meet-nonew@example.com")

    again = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)
    await job_module.find_people_job({}, str(again.run_id), str(user_id), str(goal.id))
    result = await meet_service.get_run(
        db_session, user_id=user_id, goal_id=goal.id, run_id=again.run_id
    )

    assert result.no_new_people and len(result.people) == 5


@pytest.mark.parametrize(
    "active", [["role"], ["role", "field"], ["role", "place"], list(scoring.CRITERIA)]
)
def test_every_fit_comes_with_one_reason_per_check(active):
    from itertools import product

    results = ("match", "partial", "unknown", "no")
    possible = set()
    for combo in product(results, repeat=len(active)):
        checks = {c: Check(result=r, evidence="x") for c, r in zip(active, combo, strict=True)}
        fit, rows = scoring.fit_from(checks, active)
        assert [row.criterion for row in rows] == active
        possible.add(fit)
        assert 0 <= fit <= 100
    assert max(possible) == 100 and min(possible) == 0


async def test_a_reason_the_model_gave_to_too_many_people_is_dropped_from_all():
    """A reason the model gives to three people in one run reads as a template:
    nobody keeps it. A reason given to two people still stands."""
    me = ProfileFacts(
        location="Karachi",
        skills=("cloud infrastructure", "kubernetes"),
        summary="Head of platform in cloud infrastructure.",
    )
    people = [
        candidate(
            f"Person {i}",
            f"Person {i} runs cloud infrastructure at a Karachi fintech.",
            title="Head of Product",
            org=f"Firm{i}",
            place="Karachi",
            context="They talk about cloud infrastructure and kubernetes.",
        )
        for i in range(1, 4)
    ]
    model = Answers(
        *[
            Score(
                n=i,
                role=Check(result="match", evidence="Head of Product"),
                field=Check(result="match", evidence="fintech"),
                place=Check(result="match", evidence="Karachi"),
                why="",
                common_ground=[
                    {
                        "kind": "same_problem",
                        "yours": "cloud infrastructure",
                        "theirs": "cloud infrastructure",
                        "text": "You both work on cloud infrastructure.",
                    }
                ],
            )
            for i in range(1, 4)
        ],
    )

    kept = await scoring.score(model, FINTECH_KARACHI, people, FINTECH_PLAN, Counter(), [], me=me)

    assert len(kept) == 3
    # Nobody keeps the repeated reason.
    assert all(p.common_ground == [] for p in kept)


async def test_a_one_word_filler_topic_is_never_kept_as_a_reason():
    """A one-word topic too generic to carry meaning (AI, tech) is dropped even
    when it clears the two-sided check, because it reads as filler."""
    me = ProfileFacts(location="Berlin", skills=("ai",), summary="I work on AI.")
    anna = candidate(
        "Anna Tester",
        "Anna Tester, AI researcher in Berlin.",
        title="Researcher",
        org="Lab",
        place="Berlin",
        context="Works on AI and machine learning.",
    )
    model = Answers(
        Score(
            n=1,
            role=Check(result="match", evidence="Researcher"),
            field=Check(result="match", evidence="AI"),
            place=Check(result="match", evidence="Berlin"),
            why="",
            common_ground=[
                {"kind": "same_problem", "yours": "AI", "theirs": "AI", "text": "Both AI."}
            ],
        ),
    )

    kept = await scoring.score(
        model,
        MeetPeopleIntent(who="Researchers", where=["Berlin"]),
        [anna],
        SourcingPlan(roles=["Researcher"], topics=["AI"], places=["Berlin"]),
        Counter(),
        [],
        me=me,
    )

    # Code may still add a same-place match, but the filler AI topic is not kept.
    assert kept == [anna]
    assert all(g.theirs.lower() != "ai" for g in anna.common_ground)


async def test_code_reasons_are_always_merged_in_even_when_the_model_gave_none():
    """When the model does not surface any shared ground, code's own place, school
    and skill matches still show up on the person."""
    me = ProfileFacts(location="Karachi", skills=("Python",))
    hina = candidate(
        "Hina Raza",
        "Hina Raza, Head of Product at SadaPay, a Karachi fintech.",
        title="Head of Product",
        org="SadaPay",
        place="Karachi",
    )
    # Model answers scores but hands back an empty common_ground list.
    model = Answers(
        checks(role=("match", "Head of Product"), field=("match", "fintech"),
               place=("match", "Karachi")),
    )  # fmt: skip

    kept = await scoring.score(model, FINTECH_KARACHI, [hina], FINTECH_PLAN, Counter(), [], me=me)

    assert kept == [hina]
    # Code added a same-place reason, so Hina has common ground after all.
    kinds = [g.kind for g in hina.common_ground]
    assert "same_place" in kinds


async def test_a_full_match_without_any_common_ground_is_capped_below_strong():
    """A role + field + place match on its own does not read as a strong fit:
    without a real reason to meet, the person is held in the good band."""
    hina = candidate(
        "Hina Raza",
        "Hina Raza, Head of Product at SadaPay, a Karachi fintech.",
        title="Head of Product",
        org="SadaPay",
        place="Karachi",
    )
    model = Answers(
        checks(role=("match", "Head of Product"), field=("match", "fintech"),
               place=("match", "Karachi")),
    )  # fmt: skip
    me = ProfileFacts(location="Lahore", skills=("python",), summary="Engineer who builds APIs.")

    kept = await scoring.score(model, FINTECH_KARACHI, [hina], FINTECH_PLAN, Counter(), [], me=me)

    assert kept == [hina] and hina.common_ground == []
    # Without common ground the cap holds at the top of the good band.
    assert hina.fit == scoring.FIT_WITHOUT_REASON_CAP


@pytest.mark.parametrize("criterion", scoring.CRITERIA)
def test_a_check_the_page_does_not_answer_earns_between_nothing_and_a_partial(criterion):
    points = scoring.POINTS[criterion]

    assert points["no"] < points["unknown"] < points["partial"] < points["match"]


# --- preview while sourcing runs ----------------------------------------------------


def _found(name: str, quote: str | None = None, **extra) -> SourcingFoundPerson:
    return SourcingFoundPerson(
        name=name,
        title="Product Manager",
        org="Payfast",
        sources=[SourcingPersonSource(url="https://lu.ma/x", kind="event", quote=quote or name)],
        **extra,
    )


def test_a_preview_lists_kept_people_first_then_new_ones_once_each():
    kept = [Candidate(name="Ayesha Khan", title="PM", org="Payfast")]
    found = [
        _found("Ayesha Khan"),
        _found("Bilal Ahmed"),
        _found("Omar Siddiqui", quote="Somebody else spoke."),
    ]

    shown = preview.build(kept, found)

    assert [p.name for p in shown] == ["Ayesha Khan", "Bilal Ahmed"]
    assert shown[1].source_url == "https://lu.ma/x"


async def test_the_preview_is_stored_with_the_run_and_read_only_while_it_runs():
    redis = FakeRedis()
    run_id = uuid4()
    await preview.store(redis, run_id, preview.build([], [_found("Bilal Ahmed")]))

    running = SimpleNamespace(id=run_id, status="running")
    done = SimpleNamespace(id=run_id, status="completed")
    monkeypatch_pool = pytest.MonkeyPatch()
    monkeypatch_pool.setattr(arq_pool, "get_arq_pool", lambda: redis)
    try:
        assert [p.name for p in await runs._preview(running)] == ["Bilal Ahmed"]
        assert await runs._preview(done) == []
    finally:
        monkeypatch_pool.undo()


async def test_sourcings_final_people_are_kept_as_the_preview(db_session, setup, monkeypatch):  # noqa: F811
    redis = FakeRedis()
    monkeypatch.setattr(arq_pool, "get_arq_pool", lambda: redis)
    use_sourcing(monkeypatch, FakeSourcing({0: {"people": FIVE}}))
    user_id = await make_user(db_session, "meet-preview@example.com")
    goal = await meet_goal(db_session, user_id)
    started = await meet_service.start_run(db_session, user_id=user_id, goal_id=goal.id)

    await job_module.find_people_job(
        {"redis": redis}, str(started.run_id), str(user_id), str(goal.id)
    )

    stored = json.loads(redis.values[f"meet-people:preview:{started.run_id}"])
    assert [p["name"] for p in stored] == [p["name"] for p in FIVE]
