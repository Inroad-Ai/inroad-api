"""The user's writing rules: stored in settings and given to the writer."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.settings import UserSettingsUpdate
from app.services import settings as settings_service
from app.services import writing_rules
from tests.helpers import make_user

pytestmark = pytest.mark.asyncio


def test_rules_are_trimmed_and_repeats_dropped():
    body = UserSettingsUpdate(writing_rules=["  No  hype ", "No hype", "Short"])

    assert body.writing_rules == ["No hype", "Short"]


@pytest.mark.parametrize("rules", [["   "], ["x" * 201], ["a"] * 11])
def test_unusable_rules_are_refused(rules):
    with pytest.raises(ValidationError):
        UserSettingsUpdate(writing_rules=rules)


async def test_without_rules_the_style_is_unchanged(db_session):
    user_id = await make_user(db_session, "rules-none@example.com")

    assert await writing_rules.add_to(db_session, user_id=user_id, style="") == ""
    assert await writing_rules.add_to(db_session, user_id=user_id, style="Mine\n") == "Mine\n"


async def test_saved_rules_reach_the_writer_and_can_be_cleared(db_session):
    user_id = await make_user(db_session, "rules-some@example.com")

    saved = await settings_service.update_settings(
        db_session, user_id=user_id, writing_rules=["No hype"]
    )
    with_rules = await writing_rules.add_to(db_session, user_id=user_id, style="")
    cleared = await settings_service.update_settings(db_session, user_id=user_id, writing_rules=[])

    assert saved.writing_rules == ["No hype"] and "- No hype" in with_rules
    assert cleared.writing_rules == []
    assert await writing_rules.load(db_session, user_id=user_id) == ""
