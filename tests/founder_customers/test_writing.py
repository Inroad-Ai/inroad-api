"""How we write and changing how one email sounds, through the routes. The model
is a fake; the database is real."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.db import settings as settings_db
from app.pipelines.founder_customers.services import sound, writing_style
from tests.founder_customers.test_replies import Model, _setup, api, use  # noqa: F401 - fixture

BODY = (
    "Hi Maya,\n\nI saw that you run labs for your team and that setup takes a while.\n\n"
    "I'm building Acme, which starts a lab from one file: https://acme.example/demo\n\n"
    "Who sets them up today?\n\nRegards,\nSam Lee"
)


def _urls(reply_url: str) -> tuple[str, str]:
    base, person = reply_url.removesuffix("/reply").split("/outreach/")
    return f"{base}/writing", f"{base}/outreach/{person}/sound"


@pytest.mark.asyncio
async def test_a_goal_follows_the_user_rules_until_it_has_its_own(db_session, api):  # noqa: F811
    user_id, goal, reply_url = await _setup(db_session, api, "writing@example.com")
    writing, _ = _urls(reply_url)
    await settings_db.upsert_settings(
        db_session, user_id=user_id, values={"writing_rules": ["No jargon"]}
    )

    first = (await api.get(writing)).json()
    assert first["rules"] == ["No jargon"] and first["tone"] == "like_me"
    assert first["never_friday"] is False and first["letter"] is None

    changed = await api.put(writing, json={"tone": "formal", "never_friday": True})
    assert changed.status_code == 200, changed.text
    assert changed.json()["rules"] == ["No jargon"]
    assert changed.json()["tone"] == "formal" and changed.json()["never_friday"] is True

    section = await writing_style.load(db_session, user_id=user_id, goal_id=goal.id)
    assert "No jargon" in section and "formal" in section
    friday = datetime(2027, 1, 1, 12, tzinfo=UTC)
    saturday = datetime(2027, 1, 2, 12, tzinfo=UTC)
    ids = {"user_id": user_id, "goal_id": goal.id}
    assert await writing_style.is_quiet_day(db_session, **ids, at=friday)
    assert not await writing_style.is_quiet_day(db_session, **ids, at=saturday)


@pytest.mark.asyncio
async def test_the_goal_rules_reach_the_reply(db_session, api, monkeypatch):  # noqa: F811
    _, _, reply_url = await _setup(db_session, api, "writing-reply@example.com")
    writing, _ = _urls(reply_url)
    await api.put(writing, json={"rules": ["Never use the word synergy"]})
    model = use(monkeypatch, Model())

    await api.post(reply_url, json={"their_message": "What does it cost?"})

    assert "Never use the word synergy" in model.prompts[0]


@pytest.mark.asyncio
async def test_another_users_goal_is_not_found(db_session, api):  # noqa: F811
    _, _, reply_url = await _setup(db_session, api, "writing-a@example.com")
    writing, sounds = _urls(reply_url)
    await _setup(db_session, api, "writing-b@example.com")

    assert (await api.get(writing)).status_code == 404
    assert (await api.put(writing, json={"tone": "formal"})).status_code == 404
    assert (await api.post(sounds, json={"body": BODY, "sound": "shorter"})).status_code == 404


@pytest.mark.asyncio
async def test_the_middle_is_rewritten_and_the_rest_kept(db_session, api, monkeypatch):  # noqa: F811
    _, _, reply_url = await _setup(db_session, api, "sound@example.com")
    _, sounds = _urls(reply_url)
    middle = "I'm building Acme, which starts a lab from one file: https://acme.example/demo"
    model = use(monkeypatch, Model({"text": middle}))

    answer = await api.post(sounds, json={"body": BODY, "sound": "shorter"})

    assert answer.status_code == 200, answer.text
    assert answer.json()["body"] == f"Hi Maya,\n\n{middle}\n\nRegards,\nSam Lee"
    assert "Hi Maya" not in model.prompts[0]


@pytest.mark.asyncio
async def test_a_rewrite_with_a_new_fact_is_refused(db_session, api, monkeypatch):  # noqa: F811
    _, _, reply_url = await _setup(db_session, api, "sound-bad@example.com")
    _, sounds = _urls(reply_url)
    model = use(monkeypatch, Model({"text": "Acme saves 40 hours at Google."}))

    answer = await api.post(sounds, json={"body": BODY, "instruction": "Sell it harder"})

    assert answer.status_code == 422
    assert answer.json()["error"]["code"] == "invalid_fact"
    assert len(model.prompts) == sound.TRIES


@pytest.mark.asyncio
async def test_nothing_to_change_is_refused(db_session, api):  # noqa: F811
    _, _, reply_url = await _setup(db_session, api, "sound-none@example.com")
    _, sounds = _urls(reply_url)

    answer = await api.post(sounds, json={"body": BODY})

    assert answer.json()["error"]["code"] == "sound_missing"


@pytest.mark.parametrize(
    ("new", "expected"),
    [
        ("Shall we talk on Thursday?", "the day Thursday"),
        ("I know Globex well.", "the name Globex"),
        ("See https://other.example now.", "a new link"),
        ("We save 40 minutes.", "the number 40"),
    ],
)
def test_what_a_rewrite_may_not_add(new, expected):
    assert expected in sound.problems(new, old="Who sets up your labs today?", wish="Shorter")


def test_i_is_not_taken_for_a_name():
    assert sound.problems("Maybe I'm wrong, but I think so.", old="Maybe so.", wish="Warmer") == []
