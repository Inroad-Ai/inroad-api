"""Changing a preparation, and what is kept from the notes after a call."""

from __future__ import annotations

import pytest
from sqlalchemy import update

from app.pipelines.meet_people.models.meet_people import Meeting
from tests.helpers import make_user
from tests.meet_people.fakes import meet_goal
from tests.meet_people.test_conversations import (  # noqa: F401 - fixture
    WHEN,
    Model,
    _setup,
    api,
    use,
)

pytestmark = pytest.mark.asyncio

NOTES = 'Andrew said "keep the  tool small". I will send the sensor notes.\nThey will share a list.'
ANSWER = {
    "aim": "Learn how they keep it simple.",
    "say": [{"text": "Ask about the repositories.", "fact": "F1"}],
    "they_may_ask": [
        {"question": "Why this?", "answer": "I want to learn.", "origin": "goal"},
        {"question": "What else?", "answer": None, "origin": "profile"},
    ],
    "checklist": ["Read about ripgrep", "Ask Stripe about it", "a", "b", "c", "d"],
}


async def test_a_preparation_can_be_changed_and_keeps_the_rest(db_session, api, monkeypatch):  # noqa: F811
    _, _, _, at, _ = await _setup(db_session, api, "meet-checklist@example.com")
    change = {"aim": "Ask for advice."}
    none = await api.put(f"{at}/meeting/prep", json=change)
    await api.put(f"{at}/meeting", json={"starts_at": WHEN})
    early = await api.put(f"{at}/meeting/prep", json=change)
    use(monkeypatch, Model(ANSWER))
    made = (await api.post(f"{at}/meeting/prep")).json()["prep"]

    aimed = (await api.put(f"{at}/meeting/prep", json=change)).json()["prep"]
    ticks = [{"text": "Read about ripgrep", "done": True}]
    ticked = (await api.put(f"{at}/meeting/prep", json={"checklist": ticks})).json()["prep"]
    too_many = await api.put(f"{at}/meeting/prep", json={"checklist": ticks * 5})
    await api.put(f"{at}/meeting/outcome", json={"notes": "Good"})
    after = await api.put(f"{at}/meeting/prep", json=change)

    assert none.json()["error"]["code"] == "meeting_not_found"
    assert early.json()["error"]["code"] == "prep_not_ready" and early.status_code == 409
    assert [i["text"] for i in made["checklist"]] == ["Read about ripgrep", "a", "b", "c"]
    assert made["they_may_ask"][0]["source"] == "Why you want to meet them"
    assert made["they_may_ask"][1]["source"] is None
    assert aimed == {**made, "aim": "Ask for advice."}
    assert ticked == {**aimed, "checklist": ticks}
    assert too_many.status_code == 422
    assert after.json()["error"]["code"] == "meeting_done" and after.status_code == 409


async def test_a_saved_preparation_without_the_new_parts_still_loads(db_session, api):  # noqa: F811
    _, _, person, at, _ = await _setup(db_session, api, "meet-oldprep@example.com")
    await api.put(f"{at}/meeting", json={"starts_at": WHEN})
    old = {
        "aim": "Learn.",
        "say": [],
        "they_may_ask": [{"question": "Why?", "answer": None}],
        "made_at": "2026-12-20T09:00:00Z",
    }
    await db_session.execute(
        update(Meeting)
        .where(Meeting.person_id == person.id)
        .values(prep=old, promises=[{"text": "Send it", "done": True}])
    )

    meeting = (await api.put(f"{at}/meeting/prep", json={})).json()

    assert meeting["prep"]["checklist"] == []
    assert meeting["prep"]["they_may_ask"][0]["source"] is None
    assert meeting["promises"] == [{"text": "Send it", "done": True, "by": "you", "due": None}]


async def test_a_summary_holds_only_what_the_notes_say(db_session, api, monkeypatch):  # noqa: F811
    _, _, _, at, _ = await _setup(db_session, api, "meet-quote@example.com")
    model = use(
        monkeypatch,
        Model(
            {
                "promises": [
                    {"text": "Send the sensor notes", "by": "you"},
                    {"text": "Share a list", "by": "them"},
                    {"text": "Introduce you to Stripe", "by": "them"},
                ],
                "quote": "keep the tool small",
                "remember": [
                    {"title": "Likes small tools", "detail": "Said over 12 years"},
                    {"title": "Works with Google"},
                ],
            }
        ),
    )

    body = (await api.post(f"{at}/meeting/summary", json={"notes": NOTES})).json()
    model.answer = {"quote": "keep the tool tiny", "promises": [{"text": "Call", "by": "them"}]}
    alone = (await api.post(f"{at}/meeting/summary", json={"notes": "I will call."})).json()

    assert body["quote"] == "keep the tool small"
    assert body["promises"] == [
        {"text": "Send the sensor notes", "by": "you", "due": None},
        {"text": "Share a list", "by": "them", "due": None},
    ]
    assert body["remember"] == [{"title": "Likes small tools", "detail": None}]
    # Not in the notes, and nobody else is mentioned.
    assert alone["quote"] is None and alone["promises"][0]["by"] == "you"


async def test_the_outcome_keeps_the_quote_and_what_to_remember(db_session, api):  # noqa: F811
    _, _, _, at, _ = await _setup(db_session, api, "meet-kept@example.com")
    await api.put(f"{at}/meeting", json={"starts_at": WHEN})
    remember = [{"title": "Likes small tools", "detail": None}]

    saved = await api.put(
        f"{at}/meeting/outcome",
        json={
            "notes": NOTES,
            "quote": "keep the tool small",
            "remember": remember,
            "promises": [{"text": "Share a list", "done": True, "by": "them", "due": None}],
        },
    )
    again = await api.put(f"{at}/meeting/outcome", json={"notes": NOTES + " More."})
    rewritten = await api.put(
        f"{at}/meeting/outcome", json={"notes": "Short.", "quote": "keep the tool small"}
    )

    assert saved.json()["quote"] == "keep the tool small"
    assert saved.json()["promises"] == [
        {"text": "Share a list", "done": True, "by": "them", "due": None}
    ]
    assert again.json()["quote"] == "keep the tool small" and again.json()["remember"] == remember
    assert rewritten.json()["quote"] is None and rewritten.json()["remember"] == remember


async def test_another_user_cannot_change_a_preparation(db_session, api):  # noqa: F811
    _, _, person, at, _ = await _setup(db_session, api, "meet-prep-owner@example.com")
    stranger = await make_user(db_session, "meet-prep-stranger@example.com")
    theirs = await meet_goal(db_session, stranger)
    api.sign_in(stranger)

    mine = await api.put(f"{at}/meeting/prep", json={})
    across = await api.put(
        f"/api/goals/{theirs.id}/meet-people/people/{person.id}/meeting/prep", json={}
    )

    assert mine.json()["error"]["code"] == "goal_not_found"
    assert across.json()["error"]["code"] == "person_not_found"
