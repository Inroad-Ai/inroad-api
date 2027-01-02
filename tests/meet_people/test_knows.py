"""What Introlee knows, forgetting one part, guesses and a changed message."""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.db import profiles as profiles_db
from app.models.outreach_draft import OutreachDraft
from app.models.person import Person
from app.outreach_evidence.facts import build_facts
from tests.helpers import make_user
from tests.meet_people.test_conversations import (  # noqa: F401 - fixture
    Model,
    _setup,
    api,
    use,
)

pytestmark = pytest.mark.asyncio

PROFILE = {
    "first_name": "Nadia",
    "last_name": "Khan",
    "email": "nadia@example.com",
    "location": "Karachi",
    "headline": "Sensor maker",
    "company": "Airlab",
    "skills": ["Rust"],
    "projects": [{"name": "Air sensor"}, {"name": "Search tool"}],
}


async def test_the_profile_is_listed_and_one_part_forgotten(db_session, api):  # noqa: F811
    _, _, _, _, base = await _setup(db_session, api, "knows@example.com")
    story = str(uuid4())
    arc = {
        "roles": [
            {
                "id": str(uuid4()),
                "organization": "Acme",
                "stories": [{"id": story, "title": "Built a sensor", "source": "uploaded"}],
            }
        ]
    }
    assert (await api.put("/api/profile", json=PROFILE | {"career_arc": arc})).status_code == 200

    body = (await api.get(f"{base}/knows")).json()
    projects = [i for i in body["told"] if i["id"].startswith("project:")]
    after = await api.delete(f"{base}/knows/{projects[0]['id']}")
    await api.delete(f"{base}/knows/location")
    without_company = await api.delete(f"{base}/knows/company")
    gone = await api.delete(f"{base}/knows/story:{story}")
    again = await api.delete(f"{base}/knows/{projects[0]['id']}")
    name = await api.delete(f"{base}/knows/email")
    profile = (await api.get("/api/profile")).json()

    assert [i["text"] for i in projects] == ["Air sensor", "Search tool"]
    assert [(i["id"], i["source"]) for i in body["read"]] == [(f"story:{story}", "Your upload")]
    assert {q["id"] for q in body["questions"]} == {"education"}
    assert not any("nadia@example.com" in i["text"] for i in body["told"])
    assert after.status_code == 200 and gone.json()["read"] == []
    assert [p["name"] for p in profile["projects"]] == ["Search tool"]
    assert profile["location"] is None and profile["skills"] == ["Rust"]
    told = [i["text"] for i in body["told"]]
    assert "Your headline: Sensor maker" in told and "Your company: Airlab" in told
    assert without_company.status_code == 200
    assert profile["company"] is None and profile["headline"] == "Sensor maker"
    assert profile["career_arc"]["roles"][0]["stories"] == []
    assert again.status_code == 409 and name.status_code == 422


async def test_guesses_are_counted_from_four_and_a_wrong_one_stays_gone(
    db_session,
    api,  # noqa: F811
):
    user_id, goal, person, _, base = await _setup(db_session, api, "guess@example.com")
    for n in range(3):
        db_session.add(
            Person(
                user_id=user_id,
                goal_id=goal.id,
                name=f"Person {n}",
                role_category="other",
                dedup_key=f"guess-{n}",
                location="Lahore",
                stage="contacted",
                common_ground=[{"kind": "same_school", "yours": "x", "theirs": "x", "text": "y"}],
            )
        )
    await db_session.flush()
    three = (await api.get(f"{base}/knows")).json()["guesses"]
    await db_session.execute(
        update(Person)
        .where(Person.id == person.id)
        .values(
            location="Lahore",
            stage="replied",
            common_ground=[{"kind": "same_school", "yours": "x", "theirs": "x", "text": "y"}],
        )
    )

    four = (await api.get(f"{base}/knows")).json()["guesses"]
    wrong = await api.post(f"{base}/knows/guesses/shared:same_school", json={"answer": "wrong"})
    true = await api.post(f"{base}/knows/guesses/place:lahore", json={"answer": "true"})
    unknown = await api.post(f"{base}/knows/guesses/place:nowhere", json={"answer": "true"})

    assert three == []
    assert [(g["id"], g["text"]) for g in four] == [
        ("shared:same_school", "4 of the people you wrote to went to the same school as you."),
        ("place:lahore", "4 of the people you wrote to are in Lahore."),
    ]
    assert wrong.status_code == 200 and true.json()["guesses"] == []
    assert [i["id"] for i in true.json()["told"] if i["id"].startswith("guess:")] == [
        "guess:place:lahore"
    ]
    assert unknown.status_code == 409
    forgotten = await api.delete(f"{base}/knows/guess:place:lahore")
    assert forgotten.json()["guesses"] == [] and not any(
        i["id"].startswith("guess:") for i in forgotten.json()["told"]
    )
    stranger = await make_user(db_session, "guess-stranger@example.com")
    api.sign_in(stranger)
    assert (await api.get(f"{base}/knows")).status_code == 404
    assert await profiles_db.get_profile_by_user_id(db_session, user_id=stranger) is None


async def test_a_message_is_changed_and_not_saved(db_session, api, monkeypatch):  # noqa: F811
    user_id, goal, person, at, _ = await _setup(db_session, api, "sound@example.com")
    none = await api.post(f"{at}/message/change", json={"sound": "shorter"})
    saved = "Hi Andrew,\n\nI use ripgrep to search code. Could I ask you a question?\n\nRegards,"
    db_session.add(
        OutreachDraft(
            user_id=user_id,
            goal_id=goal.id,
            person_id=person.id,
            channel="email",
            sequence_index=0,
            subject="ripgrep",
            body=saved,
        )
    )
    await db_session.flush()
    model = use(monkeypatch, Model({"text": "Hi Andrew,\n\nI use ripgrep daily.\n\nRegards,"}))

    changed = await api.post(f"{at}/message/change", json={"instruction": "Say less"})
    use(monkeypatch, Model({"text": "Hi Andrew,\n\nI led Stripe for 9 years."}))
    refused = await api.post(f"{at}/message/change", json={"sound": "warmer"})
    both = await api.post(f"{at}/message/change", json={"sound": "warmer", "instruction": "x"})
    body = await db_session.scalar(
        select(OutreachDraft.body).where(OutreachDraft.person_id == person.id)
    )

    assert none.json()["error"]["code"] == "draft_not_found" and none.status_code == 409
    assert changed.status_code == 200, changed.json()
    assert changed.json()["text"].startswith("Hi Andrew,\n\nI use ripgrep daily.")
    assert "won't write again" in changed.json()["text"]
    assert "WISH: Say less" in model.prompts[0]
    assert "CURRENT TEXT:\nI use ripgrep to search code." in model.prompts[0]
    assert refused.json()["error"]["code"] == "invalid_fact"
    assert both.status_code == 422 and body == saved


def test_nothing_found_is_never_a_fact():
    person = Person(
        name="A B",
        fit_breakdown=[{"evidence": "not stated"}, {"evidence": "Builds sensors"}],
    )

    assert [f.text for f in build_facts(person, [])] == ["Builds sensors"]
