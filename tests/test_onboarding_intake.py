"""The adaptive intake conversation: the card kept on the draft, the limits, the basis of
each fact, and that every failure answers `fallback` instead of blocking onboarding.
inroad-agents is a fake; nothing leaves the machine."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import rate_limit
from app.core.errors import AppError
from app.core.rate_limit_policies import (
    ONBOARDING_INTAKE_PER_USER,
    ONBOARDING_INTAKE_SESSION_PER_USER,
)
from app.core.security import create_access_token
from app.core.settings import settings
from app.db import onboarding_drafts as drafts_db
from app.main import app
from app.schemas.onboarding import FoundRow, IntakeTurnIn
from app.services import agents_client
from app.services.onboarding import drafts, intake, link
from app.services.onboarding.basis import basis_for
from tests.helpers import make_user

NOW = datetime(2026, 12, 1, tzinfo=UTC)

QUESTION = {"asks": "field", "text": "Which field is this about?", "choices": ["Design"]}
CARD = {
    "slots": {
        "goal": {"value": "a design internship", "basis": "told", "quote": "design internship"}
    },
    "facts": [],
    "asked": ["field"],
    "path": None,
}
ENDED = {
    "card": {
        "slots": {
            "situation": {"value": "a student", "basis": "told", "quote": "student"},
            "goal": {"value": "an internship", "basis": "told", "quote": "internship"},
            "field": {"value": "design", "basis": "told", "quote": "design"},
        },
        "facts": [],
        "asked": ["field"],
        "path": None,
    },
    "done": True,
    "question": None,
    "outcome": "confident",
    "journey": "job_seeker",
    "label": "",
    "reason": "You want an internship in design.",
    "details": {"industry": "design", "roles": ["designer"]},
    "options": [],
    "dropped": 0,
}


def reply(**changes):
    base = {
        "card": CARD,
        "done": False,
        "question": QUESTION,
        "outcome": None,
        "journey": None,
        "label": "",
        "reason": "",
        "details": {},
        "options": [],
        "dropped": 0,
    }
    return {**base, **changes}


class Agents:
    """Stands in for inroad-agents: records each call, answers what it is told to."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.answers: list[httpx.Response | Exception] = []

    def will_answer(self, body: dict | None = None, *, status: int = 200) -> None:
        self.answers.append(httpx.Response(status, json=body if body is not None else reply()))

    async def call(self, method, path, *, scope, json=None, params=None, intake=False):
        self.calls.append(
            {"method": method, "path": path, "scope": scope, "json": json, "intake": intake}
        )
        answer = self.answers.pop(0) if self.answers else httpx.Response(200, json=reply())
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def agents(monkeypatch):
    fake = Agents()
    monkeypatch.setattr(settings, "intake_enabled", True)
    monkeypatch.setattr(settings, "agents_enabled", False)
    monkeypatch.setattr(agents_client, "reachable", lambda: True)
    monkeypatch.setattr(agents_client, "call", fake.call)
    return fake


async def draft_for(db_session, email="ada@example.com", found=None):
    user_id = await make_user(db_session, email)
    await drafts_db.start_draft(
        db_session, user_id=user_id, found=found or [], ttl=timedelta(hours=1)
    )
    return user_id


def found_row(key, value, source_name, source="public"):
    return FoundRow(
        key=key,
        value=value,
        source=source,
        source_name=source_name,
        source_url="https://example.com/p",
        read_at=NOW,
    ).model_dump(mode="json")


def say(text="I am a design student looking for an internship"):
    return IntakeTurnIn(answer=text)


# --- a turn ---


async def test_a_turn_keeps_the_card_and_asks_the_next_question(db_session, agents):
    user_id = await draft_for(db_session)

    out = await intake.turn(db_session, user_id=user_id, body=say())

    assert out.fallback is False and out.done is False
    assert out.question is not None and out.question.asks == "field"
    assert out.questions == 1
    stored = await drafts_db.get_draft(db_session, user_id=user_id)
    assert stored.intake["card"] == CARD and stored.intake["question"] == QUESTION
    assert stored.intake_turns == 1


async def test_the_card_sent_to_the_browser_never_has_a_quote(db_session, agents):
    user_id = await draft_for(db_session)

    out = await intake.turn(db_session, user_id=user_id, body=say())
    draft = await drafts.get_draft(db_session, user_id=user_id)

    assert out.card is not None and out.card.slots["goal"].value == "a design internship"
    assert "quote" not in out.model_dump_json()
    assert "quote" not in draft.model_dump_json()
    stored = await drafts_db.get_draft(db_session, user_id=user_id)
    assert stored.intake["card"]["slots"]["goal"]["quote"] == "design internship"


async def test_the_call_to_agents_carries_the_answer_the_card_and_the_facts(db_session, agents):
    rows = [
        found_row("role", "Product designer", "Your website"),
        found_row("company", "Acme", "Your GitHub profile"),
        found_row("website", "https://ada.example", "Your GitHub profile"),
    ]
    user_id = await draft_for(db_session, found=rows)

    await intake.turn(db_session, user_id=user_id, body=say("first answer"))
    agents.will_answer(reply(question=None, done=True, outcome="assumed", card=ENDED["card"]))
    await intake.turn(db_session, user_id=user_id, body=say("second answer"))

    first, second = agents.calls
    assert (first["method"], first["path"], first["scope"]) == (
        "POST",
        "/v1/intake/turn",
        "plans:read",
    )
    assert first["json"]["card"] == {} and first["json"]["answer"] == "first answer"
    assert first["intake"] is True and settings.agents_enabled is False
    assert {"label": "Role", "value": "Product designer", "basis": "likely"} in first["json"][
        "facts"
    ]
    assert {"label": "Company", "value": "Acme", "basis": "likely"} in first["json"]["facts"]
    assert all(f["label"] != "Website" for f in first["json"]["facts"])
    assert second["json"]["card"] == CARD
    assert second["json"]["question"] == "Which field is this about?"


async def test_the_resume_adds_its_latest_title_and_skills_as_verified_facts(
    db_session, agents, monkeypatch
):
    user_id = await draft_for(db_session)
    parsed = {"work_history": [{"title": "Designer"}], "skills": ["Figma", "Sketch"]}

    async def profile(db, *, user_id):
        return SimpleNamespace(resume_parsed_json=parsed)

    monkeypatch.setattr(intake.profiles_db, "get_profile_by_user_id", profile)

    await intake.turn(db_session, user_id=user_id, body=say())

    facts = agents.calls[0]["json"]["facts"]
    assert {"label": "Latest title", "value": "Designer", "basis": "verified"} in facts
    assert {"label": "Skills", "value": "Figma, Sketch", "basis": "verified"} in facts


async def test_a_finished_talk_stores_how_it_ended_and_answers_again_without_a_call(
    db_session, agents
):
    user_id = await draft_for(db_session)
    agents.will_answer(ENDED)

    out = await intake.turn(db_session, user_id=user_id, body=say())
    again = await intake.turn(db_session, user_id=user_id, body=say("one more thing"))

    assert out.done is True and out.outcome == "confident" and out.journey == "job_seeker"
    assert out.question is None and out.details.industry == "design"
    assert again == out
    assert len(agents.calls) == 1
    assert (await drafts_db.get_draft(db_session, user_id=user_id)).intake_turns == 1


async def test_options_are_kept_when_it_ends_unsure(db_session, agents):
    user_id = await draft_for(db_session)
    options = [{"journey": "job_seeker", "label": "Job search", "reason": "You want a role."}]
    agents.will_answer({**ENDED, "outcome": "options", "journey": "job_seeker", "options": options})

    out = await intake.turn(db_session, user_id=user_id, body=say())

    assert out.outcome == "options" and [o.journey for o in out.options] == ["job_seeker"]


async def test_restart_reads_the_new_words_after_a_finished_talk(db_session, agents):
    user_id = await draft_for(db_session)
    agents.will_answer(ENDED)
    await intake.turn(db_session, user_id=user_id, body=say("I want a job in design"))
    agents.will_answer({**ENDED, "journey": "founder"})

    edited = IntakeTurnIn(answer="I want customers for my studio", restart=True)
    out = await intake.turn(db_session, user_id=user_id, body=edited)

    assert out.journey == "founder"
    sent = agents.calls[1]["json"]
    assert (sent["card"], sent["answer"]) == ({}, "I want customers for my studio")
    draft = await drafts.get_draft(db_session, user_id=user_id)
    assert draft.intake_result is not None and draft.intake_result.journey == "founder"
    assert draft.intake_answers == ["I want customers for my studio"]


async def test_a_restart_that_fails_still_drops_the_old_ending(db_session, agents):
    user_id = await draft_for(db_session)
    agents.will_answer(ENDED)
    await intake.turn(db_session, user_id=user_id, body=say())
    agents.answers.append(httpx.Response(503, json={}))

    edited = IntakeTurnIn(answer="something else entirely", restart=True)
    out = await intake.turn(db_session, user_id=user_id, body=edited)

    assert out.fallback is True
    draft = await drafts.get_draft(db_session, user_id=user_id)
    assert draft.intake_result is None and draft.intake is None


# --- a refresh picks it up ---


async def test_the_draft_resumes_the_talk_with_its_pending_question(db_session, agents):
    user_id = await draft_for(db_session)
    await intake.turn(db_session, user_id=user_id, body=say())

    draft = await drafts.get_draft(db_session, user_id=user_id)

    assert draft.intake is not None and draft.intake.slots["goal"].basis == "told"
    assert draft.intake_question is not None and draft.intake_question.text.startswith("Which")
    assert draft.intake_result is None and draft.intake_questions == 1


async def test_the_draft_resumes_with_every_answer_so_far(db_session, agents):
    user_id = await draft_for(db_session)
    await intake.turn(db_session, user_id=user_id, body=say("I am a nurse in Lahore"))
    await intake.turn(db_session, user_id=user_id, body=say("  Remote  "))

    draft = await drafts.get_draft(db_session, user_id=user_id)

    assert draft.intake_answers == ["I am a nurse in Lahore", "Remote"]


async def test_a_finished_talk_resumes_with_its_ending(db_session, agents):
    user_id = await draft_for(db_session)
    agents.will_answer(ENDED)
    await intake.turn(db_session, user_id=user_id, body=say())

    draft = await drafts.get_draft(db_session, user_id=user_id)

    assert draft.intake_result is not None and draft.intake_result.outcome == "confident"
    assert draft.intake_question is None


async def test_a_draft_with_no_talk_has_no_intake(db_session):
    user_id = await draft_for(db_session)
    draft = await drafts.get_draft(db_session, user_id=user_id)
    assert draft.intake is None and draft.intake_question is None and draft.intake_questions == 0


async def test_discarding_the_draft_removes_the_talk(db_session, agents):
    user_id = await draft_for(db_session)
    await intake.turn(db_session, user_id=user_id, body=say())

    await drafts.discard(db_session, user_id=user_id)

    assert await drafts_db.get_draft(db_session, user_id=user_id) is None


# --- fallback, never an error ---


def assert_fallback(out):
    assert out.fallback is True
    assert (out.done, out.question, out.outcome, out.journey, out.card) == (
        False,
        None,
        None,
        None,
        None,
    )
    assert (out.label, out.reason, out.options, out.questions) == ("", "", [], 0)


async def test_switched_off_asks_the_fixed_questions(db_session, agents, monkeypatch):
    monkeypatch.setattr(settings, "intake_enabled", False)
    user_id = await draft_for(db_session)

    assert_fallback(await intake.turn(db_session, user_id=user_id, body=say()))
    assert agents.calls == []


async def test_no_agents_address_asks_the_fixed_questions(db_session, agents, monkeypatch):
    monkeypatch.setattr(agents_client, "reachable", lambda: False)
    user_id = await draft_for(db_session)

    assert_fallback(await intake.turn(db_session, user_id=user_id, body=say()))
    assert agents.calls == []


async def test_no_draft_means_the_fixed_questions(db_session, agents):
    user_id = await make_user(db_session, "nodraft@example.com")

    assert_fallback(await intake.turn(db_session, user_id=user_id, body=say()))
    assert agents.calls == []


async def test_an_expired_draft_means_the_fixed_questions(db_session, agents):
    user_id = await draft_for(db_session)
    await drafts_db.save_edits(
        db_session, user_id=user_id, values={"expires_at": datetime.now(UTC) - timedelta(minutes=1)}
    )

    assert_fallback(await intake.turn(db_session, user_id=user_id, body=say()))
    assert agents.calls == []


async def test_the_daily_session_cap_stops_a_new_talk_only(db_session, agents, rate_limit_store):
    first = await draft_for(db_session, "first@example.com")
    second = await draft_for(db_session, "second@example.com")
    await intake.turn(db_session, user_id=first, body=say())
    key = rate_limit._key(ONBOARDING_INTAKE_SESSION_PER_USER, str(second))
    rate_limit_store.counts[key] = ONBOARDING_INTAKE_SESSION_PER_USER.limit

    assert_fallback(await intake.turn(db_session, user_id=second, body=say()))
    # The talk already started goes on: the cap counts conversations, not turns.
    rate_limit_store.counts[rate_limit._key(ONBOARDING_INTAKE_SESSION_PER_USER, str(first))] = (
        ONBOARDING_INTAKE_SESSION_PER_USER.limit
    )
    again = await intake.turn(db_session, user_id=first, body=say("more"))
    assert again.fallback is False


async def test_a_conversation_counts_once_against_the_daily_cap(
    db_session, agents, rate_limit_store
):
    user_id = await draft_for(db_session)
    await intake.turn(db_session, user_id=user_id, body=say())
    await intake.turn(db_session, user_id=user_id, body=say("again"))

    key = rate_limit._key(ONBOARDING_INTAKE_SESSION_PER_USER, str(user_id))
    assert rate_limit_store.counts[key] == 1


async def test_failed_first_tries_count_as_one_conversation(db_session, agents, rate_limit_store):
    user_id = await draft_for(db_session)
    agents.answers = [httpx.Response(503, json={}) for _ in range(3)]
    for _ in range(3):
        await intake.turn(db_session, user_id=user_id, body=say())

    out = await intake.turn(db_session, user_id=user_id, body=say())

    key = rate_limit._key(ONBOARDING_INTAKE_SESSION_PER_USER, str(user_id))
    assert out.fallback is False and rate_limit_store.counts[key] == 1


async def test_a_restart_does_not_count_a_new_conversation(db_session, agents, rate_limit_store):
    user_id = await draft_for(db_session)
    await intake.turn(db_session, user_id=user_id, body=say())
    await intake.turn(db_session, user_id=user_id, body=IntakeTurnIn(answer="new", restart=True))

    key = rate_limit._key(ONBOARDING_INTAKE_SESSION_PER_USER, str(user_id))
    assert rate_limit_store.counts[key] == 1


async def test_the_turn_cap_hands_over_to_the_fixed_questions(db_session, agents, monkeypatch):
    monkeypatch.setattr(settings, "intake_max_turns_per_session", 2)
    user_id = await draft_for(db_session)

    await intake.turn(db_session, user_id=user_id, body=say("one"))
    await intake.turn(db_session, user_id=user_id, body=say("two"))
    third = await intake.turn(db_session, user_id=user_id, body=say("three"))

    assert_fallback(third)
    assert len(agents.calls) == 2


async def test_the_hourly_limit_hands_over_without_an_error(db_session, agents, rate_limit_store):
    user_id = await draft_for(db_session)
    key = rate_limit._key(ONBOARDING_INTAKE_PER_USER, str(user_id))
    rate_limit_store.counts[key] = ONBOARDING_INTAKE_PER_USER.limit

    assert_fallback(await intake.turn(db_session, user_id=user_id, body=say()))
    assert agents.calls == []


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(503, json={"detail": "x"}),
        httpx.Response(200, json={"not": "a turn"}),
        httpx.Response(200, text="not json"),
        AppError("agents_unavailable", "down", status_code=503),
    ],
)
async def test_any_agents_failure_hands_over_and_keeps_no_talk(db_session, agents, failure):
    user_id = await draft_for(db_session)
    agents.answers.append(failure)

    assert_fallback(await intake.turn(db_session, user_id=user_id, body=say()))

    stored = await drafts_db.get_draft(db_session, user_id=user_id)
    assert stored.intake == {} and stored.intake_turns == 0
    draft = await drafts.get_draft(db_session, user_id=user_id)
    assert draft.intake is None and draft.intake_answers == []


async def test_nothing_the_person_wrote_is_logged(db_session, agents, caplog):
    user_id = await draft_for(db_session)
    agents.will_answer({"bad": "answer"})

    with caplog.at_level("DEBUG"):
        await intake.turn(db_session, user_id=user_id, body=say("my secret plan xyzzy"))

    assert "xyzzy" not in caplog.text


# --- over HTTP ---


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def headers():
    return {"Authorization": f"Bearer {create_access_token(UUID(int=1))}"}


def test_the_route_is_in_the_api(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert "post" in paths["/api/onboarding/intake/turn"]


def test_the_route_needs_a_session(client):
    assert client.post("/api/onboarding/intake/turn", json={"answer": "hi"}).status_code == 401


@pytest.mark.parametrize("body", [{"answer": ""}, {"answer": "   "}, {}, {"answer": "x" * 1201}])
def test_the_route_rejects_an_empty_or_huge_answer(client, body):
    response = client.post("/api/onboarding/intake/turn", json=body, headers=headers())
    assert response.status_code == 422


# --- how sure we are ---


@pytest.mark.parametrize(
    ("source", "source_name", "expected"),
    [
        ("told", None, "told"),
        ("connected", "Your Google account", "verified"),
        ("public", "Your GitHub profile", "likely"),
        ("public", "Your company's website", "likely"),
        ("public", "Your Gravatar profile", "likely"),
        ("public", "Your website", "likely"),
        ("public", "Some other page", "guess"),
        ("unknown", None, "guess"),
    ],
)
def test_basis_follows_where_the_fact_came_from(source, source_name, expected):
    assert basis_for(source=source, source_name=source_name) == expected


async def test_rows_in_the_draft_carry_a_basis(db_session):
    rows = [
        found_row("company", "Acme", "Your GitHub profile"),
        found_row("location", "Lahore", "Mystery page"),
        found_row("role", "Designer", "Your website"),
    ]
    user_id = await draft_for(db_session, found=rows)
    await drafts_db.save_edits(
        db_session, user_id=user_id, values={"draft": {"rows": {"location": "Karachi"}}}
    )

    draft = await drafts.get_draft(db_session, user_id=user_id)

    assert {r.key: r.basis for r in draft.rows} == {
        "company": "likely",
        "role": "likely",
        "location": "told",
    }


async def test_a_page_the_person_pasted_is_verified():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "html_url": "https://github.com/ada",
                "name": "Ada",
                "company": "Acme",
                "location": "Lahore",
            },
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    out = await link.read_link("https://github.com/ada", github_http=http, web_http=http)

    assert out.rows and {row.basis for row in out.rows} == {"verified"}


def test_the_limits_are_in_place():
    assert ONBOARDING_INTAKE_PER_USER.limit == 30
    assert ONBOARDING_INTAKE_SESSION_PER_USER.window_seconds == 24 * 3600
    assert ONBOARDING_INTAKE_SESSION_PER_USER.limit == settings.intake_sessions_per_day
    assert type(settings).model_fields["intake_enabled"].default is False


async def test_the_draft_table_has_the_intake_columns(test_database_url):
    import sqlalchemy as sa
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(test_database_url)
    try:
        async with engine.connect() as connection:
            columns = await connection.run_sync(
                lambda conn: {
                    c["name"]: c["nullable"]
                    for c in sa.inspect(conn).get_columns("onboarding_drafts")
                }
            )
    finally:
        await engine.dispose()

    assert columns["intake"] is True
    assert columns["intake_turns"] is False
