"""What a model likes to invent, and the parts of a message it may not touch."""

from __future__ import annotations

import pytest

from app.models.outreach_draft import OutreachDraft
from app.pipelines.meet_people.services import claims, letter
from app.services.outreach import OPT_OUT_LINE
from tests.meet_people.test_conversations import (  # noqa: F401 - fixture
    WHEN,
    Model,
    _setup,
    api,
    use,
)
from tests.meet_people.test_writing import Writer

pytestmark = pytest.mark.asyncio

SAVED = (
    "Hi Andrew,\n\nI build software for heat pump installers.\n\n"
    f"Regards,\nNadia Khan\n\n{OPT_OUT_LINE}"
)
FOLLOWING = "I am an engineer and have been following your work at your company."


@pytest.mark.parametrize(
    "text",
    [
        FOLLOWING,
        "I am a big fan of ripgrep.",
        "I've read your posts.",
        "We have met before.",
        "I heard your talk.",
        "I have long admired how you work.",
        "Great meeting you.",
    ],
)
def test_a_relation_no_fact_states_is_caught(text):
    assert claims.invented(text, ["Built ripgrep"])


@pytest.mark.parametrize(
    "text",
    [
        "I would love to hear how you work.",
        "Have you read about this?",
        "I would love your advice.",
        "Happy to meet if you like.",
    ],
)
def test_an_ordinary_line_is_left(text):
    assert not claims.invented(text, ["Built ripgrep"]) and not claims.opts_out(text)


def test_a_claim_a_fact_states_is_allowed():
    assert not claims.invented("I have read your posts.", ["I have read their blog for a year"])


def test_the_users_field_is_not_theirs():
    ask = {"mine": ["I build heat pump software"], "theirs": ["Dev works on carbon"], "name": "Dev"}

    assert claims.given_to_them("Learn how Dev sells their heat pump software.", **ask)
    assert claims.given_to_them("How is Dev's heat pump work going?", **ask)
    assert not claims.given_to_them("Ask about their carbon software.", **ask)


def test_a_message_keeps_its_greeting_sign_off_and_one_opt_out_line():
    parts = letter.parts(SAVED)

    assert parts.body == "I build software for heat pump installers."
    assert parts.with_body("New words.") == (
        f"Hi Andrew,\n\nNew words.\n\nRegards,\nNadia Khan\n\n{OPT_OUT_LINE}"
    )


async def _with_draft(db_session, api, login: str):  # noqa: F811
    user_id, goal, person, at, base = await _setup(db_session, api, login)
    db_session.add(
        OutreachDraft(
            user_id=user_id,
            goal_id=goal.id,
            person_id=person.id,
            channel="email",
            sequence_index=0,
            subject="Hello",
            body=SAVED,
        )
    )
    await db_session.flush()
    return person, at, base


async def test_a_changed_message_never_gets_an_opt_out_of_its_own(
    db_session,
    api,  # noqa: F811
    monkeypatch,
):
    _, at, _ = await _with_draft(db_session, api, "optout@example.com")
    bad = "I build software for heat pump installers. Please do not write again."
    model = use(monkeypatch, Model({"text": bad}))

    refused = await api.post(f"{at}/message/change", json={"sound": "warmer"})
    good = "I build software for heat pump installers and would love to hear from you."
    use(monkeypatch, Model({"text": f"Hi Andrew,\n\n{good}\n\nBest,\nNadia\n\n{OPT_OUT_LINE}"}))
    changed = (await api.post(f"{at}/message/change", json={"sound": "warmer"})).json()

    assert refused.json()["error"]["code"] == "invalid_fact"
    assert OPT_OUT_LINE not in model.prompts[0] and "Regards" not in model.prompts[0]
    assert changed["text"] == f"Hi Andrew,\n\n{good}\n\nRegards,\nNadia Khan\n\n{OPT_OUT_LINE}"


async def test_prep_drops_invented_relations_and_mixed_fields(
    db_session,
    api,  # noqa: F811
    monkeypatch,
):
    _, _, _, at, _ = await _setup(db_session, api, "prep-claims@example.com")
    profile = {
        "first_name": "Nadia",
        "last_name": "Khan",
        "email": "nadia@example.com",
        "summary": "I build heat pump software",
    }
    assert (await api.put("/api/profile", json=profile)).status_code == 200
    await api.put(f"{at}/meeting", json={"starts_at": WHEN})
    model = use(
        monkeypatch,
        Model(
            {
                "aim": "Learn how Andrew approaches sales for their heat pump software.",
                "say": [
                    {"text": FOLLOWING, "fact": "F1"},
                    {"text": "Ask about the repositories.", "fact": "F1"},
                ],
                "they_may_ask": [{"question": "What do you do?", "answer": "I am a fan."}],
                "checklist": ["Read about their heat pump software"],
            }
        ),
    )

    prep = (await api.post(f"{at}/meeting/prep")).json()["prep"]

    assert [line["text"] for line in prep["say"]] == ["Ask about the repositories."]
    assert "heat pump" not in prep["aim"] and prep["checklist"] == []
    assert prep["they_may_ask"][0]["answer"] is None
    assert "=== THE USER (these facts are about the user" in model.prompts[0]


async def test_a_reply_with_an_invented_relation_is_refused(
    db_session,
    api,  # noqa: F811
    monkeypatch,
):
    _, _, _, at, _ = await _setup(db_session, api, "reply-claims@example.com")
    model = use(monkeypatch, Model({"text": f"Thanks. {FOLLOWING}"}))

    refused = await api.post(f"{at}/reply", json={"their_message": "Sure"})

    assert refused.json()["error"]["code"] == "invalid_fact" and len(model.prompts) == 2


async def test_an_introduction_change_refuses_both(db_session, api, monkeypatch):  # noqa: F811
    _, _, _, _, base = await _setup(db_session, api, "intro-claims@example.com")
    profile = {
        "first_name": "Nadia",
        "last_name": "Khan",
        "email": "nadia@example.com",
        "summary": "I build heat pump software",
    }
    await api.put("/api/profile", json=profile)
    ask = {"length": "one_line", "wish": "Warmer"}

    for text in (FOLLOWING, "I build heat pump software. Please do not write again."):
        use(monkeypatch, Model({"text": text}))
        refused = await api.post(f"{base}/introduction/change", json=ask)
        assert refused.json()["error"]["code"] == "invalid_fact", text


async def test_a_sample_that_tells_them_not_to_write_is_refused(
    db_session,
    api,  # noqa: F811
    monkeypatch,
):
    _, _, _, _, base = await _setup(db_session, api, "sample-claims@example.com")
    message = (
        "Your ripgrep repositories are a tool I keep coming back to, and I am trying to learn "
        "how people keep a small tool clear as it grows. Could I ask you about how you decide "
        "what to leave out? Please do not write again."
    )
    answer = {"fact_id": "source-0", "noticed": "", "ask": "", "subject": "rg", "message": message}
    writer = use(monkeypatch, Writer(answer))

    refused = await api.post(f"{base}/writing/preview", json={})

    assert refused.json()["error"]["code"] == "draft_not_usable" and len(writer.prompts) == 2


def test_a_greeting_on_the_same_line_is_kept():
    parts = letter.parts("Hi Leila, I build software.\n\nRegards,\nNadia")

    assert (parts.greeting, parts.body) == ("Hi Leila,", "I build software.")
    assert (
        parts.with_body("New words.")
        == f"Hi Leila, New words.\n\nRegards,\nNadia\n\n{OPT_OUT_LINE}"
    )
    assert letter.parts("Hi Leila,\n\nHello.").greeting == "Hi Leila,"


async def test_a_mixed_aim_is_tried_once_more_then_built_from_the_reason(
    db_session,
    api,  # noqa: F811
    monkeypatch,
):
    _, goal, _, at, _ = await _setup(db_session, api, "prep-aim@example.com")
    profile = {
        "first_name": "Nadia",
        "last_name": "Khan",
        "email": "nadia@example.com",
        "summary": "I build software for heat pump installers",
    }
    assert (await api.put("/api/profile", json=profile)).status_code == 200
    await api.put(f"{at}/meeting", json={"starts_at": WHEN})
    model = use(
        monkeypatch,
        Model(
            {
                "aim": "To learn how Andrew sells software for heat pump installers.",
                "checklist": ["Note how Andrew sells to heat pump installers"],
            }
        ),
    )

    prep = (await api.post(f"{at}/meeting/prep")).json()["prep"]

    assert len(model.prompts) == 2
    assert prep["aim"] == goal.intent["why"] and prep["checklist"] == []
