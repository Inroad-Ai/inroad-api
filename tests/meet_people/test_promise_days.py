"""The day a promise is due comes from the notes, or from the user."""

from __future__ import annotations

from datetime import date

import pytest

from app.pipelines.meet_people.services.promise_days import due_date
from tests.meet_people.test_conversations import (  # noqa: F401 - fixture
    Model,
    _setup,
    api,
    use,
)

# A Wednesday.
SAID = date(2027, 1, 6)


@pytest.mark.parametrize(
    ("words", "due"),
    [
        ("by Friday", date(2027, 1, 8)),
        ("on Wednesday", date(2027, 1, 13)),
        ("tomorrow", date(2027, 1, 7)),
        ("by 20 January", date(2027, 1, 20)),
        ("Jan 3rd", date(2028, 1, 3)),
        ("2027-02-01", date(2027, 2, 1)),
        ("31 February", None),
        ("soon", None),
        ("next month", None),
    ],
)
def test_a_named_day_is_worked_out(words, due):
    assert due_date(words, SAID) == due


async def test_a_promise_has_a_day_only_when_the_notes_name_it(db_session, api, monkeypatch):  # noqa: F811
    _, _, _, at, _ = await _setup(db_session, api, "meet-due@example.com")
    await api.put(f"{at}/meeting", json={"starts_at": "2027-01-06T11:00:00Z"})
    promised = [
        {"text": "Send the notes", "day": "by Friday"},
        {"text": "Call", "day": "Monday"},
        {"text": "Write"},
    ]
    use(monkeypatch, Model({"promises": promised}))
    notes = "I will send the notes by Friday, call, and write."

    summary = (await api.post(f"{at}/meeting/summary", json={"notes": notes})).json()
    saved = await api.put(
        f"{at}/meeting/outcome",
        json={"notes": notes, "promises": [{"text": "Write", "due": "2027-01-11"}]},
    )

    assert [p["due"] for p in summary["promises"]] == ["2027-01-08", None, None]
    assert saved.json()["promises"][0]["due"] == "2027-01-11"
