"""The tone, what was learnt from edits, and a sample message."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.models.outreach_draft import OutreachDraft
from app.outreach_learning import db as edits_db
from app.outreach_learning import service as learning
from app.services import writing_rules
from tests.helpers import make_user
from tests.meet_people.test_conversations import (  # noqa: F401 - fixture
    Model,
    _setup,
    api,
    use,
)

pytestmark = pytest.mark.asyncio

OLD = "I hope this message finds you well. I would love to pick your brain. Are you free?"
NEW = "I read your notes on search tools. Are you free?"


class Writer(Model):
    """The writer passes its instructions beside the prompt."""

    async def generate_structured(self, prompt: str, schema, **_):
        self.prompts.append(prompt)
        return schema.model_validate(self.answer)


async def test_the_tone_is_one_more_rule_and_like_me_adds_nothing(db_session, api):  # noqa: F811
    user_id = await make_user(db_session, "tone@example.com")
    api.sign_in(user_id)
    await api.put("/api/settings", json={"writing_rules": ["No emojis"]})
    plain = await writing_rules.load(db_session, user_id=user_id)

    saved = await api.put("/api/settings", json={"writing_tone": "formal"})
    formal = await writing_rules.load(db_session, user_id=user_id)
    back = await api.put("/api/settings", json={"writing_tone": "like_me"})

    assert saved.json()["writing_tone"] == "formal"
    assert formal == plain + "\n- Write in a formal, polite way."
    assert back.json()["writing_tone"] == "like_me"
    assert await writing_rules.load(db_session, user_id=user_id) == plain
    assert plain == writing_rules.section(["No emojis"])
    assert (await api.put("/api/settings", json={"writing_tone": "loud"})).status_code == 422


async def test_what_was_changed_in_drafts_is_counted(db_session, api):  # noqa: F811
    user_id, _, person, _, base = await _setup(db_session, api, "learned@example.com")
    empty = (await api.get(f"{base}/writing")).json()
    for before in (OLD, OLD.replace("Are you free?", "Is Friday good?")):
        await learning.record_edit(
            db_session,
            user_id=user_id,
            person_id=person.id,
            sequence_index=0,
            before=before,
            after=NEW,
        )

    body = (await api.get(f"{base}/writing")).json()

    assert empty == {"tone": "like_me", "learned": [], "learned_from": 0}
    assert body["learned_from"] == 2
    assert body["learned"][0] == {
        "before": "I hope this message finds you well.",
        "after": "I read your notes on search tools.",
        "times": 2,
    }
    assert len(body["learned"]) == 3


async def test_a_sample_is_written_with_unsaved_rules_and_nothing_is_kept(
    db_session,
    api,  # noqa: F811
    monkeypatch,
):
    _, _, person, at, base = await _setup(db_session, api, "sample@example.com")
    message = (
        "Your ripgrep repositories are a tool I keep coming back to, and I am trying to learn "
        "how people keep a small tool clear as it grows. Could I ask you a question "
        "about how you decide what to leave out? I would be glad to hear it."
    )
    writer = use(
        monkeypatch,
        Writer(
            {
                "fact_id": "source-0",
                "noticed": "",
                "ask": "",
                "subject": "ripgrep",
                "message": message,
            }
        ),
    )

    body = await api.post(
        f"{base}/writing/preview",
        json={"writing_rules": ["No emojis"], "writing_tone": "direct"},
    )

    assert body.status_code == 200, body.json()
    sample = body.json()
    assert sample["person_id"] == str(person.id) and sample["name"] == "Andrew Gallant"
    assert sample["subject"] == "ripgrep" and sample["words"] == len(sample["body"].split())
    assert "No emojis" in writer.prompts[0] and "Be direct" in writer.prompts[0]
    assert await db_session.scalar(select(func.count()).select_from(OutreachDraft)) == 0
    assert (await edits_db.recent_edits(db_session, user_id=person.user_id, limit=1)) == []

    await api.put(f"{at}/not-now", json={})
    nobody = await api.post(f"{base}/writing/preview", json={})
    assert nobody.json()["error"]["code"] == "nobody_to_write_to" and nobody.status_code == 409
