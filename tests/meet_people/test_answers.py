"""Their answer and the reply to it: kept, private, and gone with the person."""

from __future__ import annotations

import logging

import pytest
from sqlalchemy import delete, select

from app.db import users as users_db
from app.models.person import Person
from app.pipelines.meet_people.models.meet_people import MeetAnswer
from tests.helpers import make_user
from tests.meet_people.fakes import meet_goal
from tests.meet_people.test_conversations import (  # noqa: F401 - fixture
    SECRET,
    Model,
    _setup,
    _shown,
    api,
    use,
)

pytestmark = pytest.mark.asyncio


async def _saved(db_session) -> list[MeetAnswer]:
    return list(await db_session.scalars(select(MeetAnswer)))


async def test_a_pasted_answer_is_kept_and_marks_them_answered(db_session, api, caplog):  # noqa: F811
    _, _, _, at, base = await _setup(db_session, api, "meet-answer@example.com")
    caplog.set_level(logging.DEBUG)
    early = await api.put(f"{at}/answer", json={"draft": "Hello"})

    pasted = (await api.put(f"{at}/answer", json={"their_text": SECRET})).json()
    edited = (await api.put(f"{at}/answer", json={"draft": "Thanks."})).json()
    again = (await api.put(f"{at}/answer", json={"their_text": SECRET})).json()
    newer = (await api.put(f"{at}/answer", json={"their_text": "And another."})).json()
    removed = await api.delete(f"{at}/answer")
    after = await _shown(api, base)

    assert early.status_code == 404 and early.json()["error"]["code"] == "answer_not_found"
    assert pasted["conversation"] == "answered" and pasted["answered_at"]
    assert pasted["answer"]["their_text"] == SECRET and pasted["answer"]["draft"] is None
    assert edited["answer"]["draft"] == "Thanks."
    assert again["answer"] == edited["answer"]
    assert newer["answer"]["draft"] is None
    assert removed.status_code == 204 and after["answer"] is None
    assert after["conversation"] == "answered"
    ours = [r.getMessage() for r in caplog.records if not r.name.startswith("sqlalchemy")]
    assert not any(SECRET in m for m in ours)


async def test_a_written_reply_is_kept_with_what_it_answers(db_session, api, monkeypatch):  # noqa: F811
    _, _, _, at, base = await _setup(db_session, api, "meet-kept-reply@example.com")
    use(monkeypatch, Model({"text": "Wednesday works."}))

    await api.post(f"{at}/reply", json={"their_message": "Can you do Wednesday?"})
    shown = await _shown(api, base)

    assert shown["answer"]["their_text"] == "Can you do Wednesday?"
    assert shown["answer"]["draft"] == "Wednesday works."


async def test_saved_texts_go_with_the_person_and_the_account(db_session, api):  # noqa: F811
    user_id, _, person, at, _ = await _setup(db_session, api, "meet-gone@example.com")
    await api.put(f"{at}/answer", json={"their_text": SECRET})
    await db_session.execute(delete(Person).where(Person.id == person.id))
    assert await _saved(db_session) == []

    user_id, _, _, at, _ = await _setup(db_session, api, "meet-gone2@example.com")
    await api.put(f"{at}/answer", json={"their_text": SECRET})
    await users_db.delete_user(db_session, user_id=user_id)
    assert await _saved(db_session) == []


async def test_another_user_cannot_read_or_change_an_answer(db_session, api):  # noqa: F811
    _, _, person, at, _ = await _setup(db_session, api, "meet-private@example.com")
    await api.put(f"{at}/answer", json={"their_text": SECRET})
    stranger = await make_user(db_session, "meet-private-stranger@example.com")
    theirs = await meet_goal(db_session, stranger)
    api.sign_in(stranger)
    across = f"/api/goals/{theirs.id}/meet-people/people/{person.id}/answer"

    codes = [
        (await api.put(f"{at}/answer", json={"draft": "x"})).json()["error"]["code"],
        (await api.put(across, json={"their_text": "x"})).json()["error"]["code"],
        (await api.delete(across)).json()["error"]["code"],
    ]

    assert codes == ["goal_not_found", "person_not_found", "person_not_found"]
    assert [a.their_text for a in await _saved(db_session)] == [SECRET]
