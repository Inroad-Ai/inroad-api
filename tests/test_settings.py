"""Follow-up cadence settings: the default before any row exists, the
update round trip, and that it's scoped per user."""

from __future__ import annotations

from app.core.settings import settings as app_settings
from app.schemas.settings import FollowUpCadence
from app.services import settings as settings_service
from tests.helpers import make_user


async def test_a_fresh_account_reads_as_the_default_cadence(db_session):
    user_id = await make_user(db_session, "fresh@settings.test")

    settings = await settings_service.get_settings(db_session, user_id=user_id)

    assert settings.follow_up_cadence == FollowUpCadence.standard
    assert settings.max_sequence_index == 2


async def test_updating_persists_and_is_read_back(db_session):
    user_id = await make_user(db_session, "update@settings.test")

    updated = await settings_service.update_settings(
        db_session, user_id=user_id, follow_up_cadence=FollowUpCadence.aggressive
    )
    assert updated.follow_up_cadence == FollowUpCadence.aggressive
    assert updated.max_sequence_index == 3

    reread = await settings_service.get_settings(db_session, user_id=user_id)
    assert reread.follow_up_cadence == FollowUpCadence.aggressive
    assert reread.max_sequence_index == 3


async def test_light_cadence_has_the_smallest_limit(db_session):
    user_id = await make_user(db_session, "light@settings.test")

    updated = await settings_service.update_settings(
        db_session, user_id=user_id, follow_up_cadence=FollowUpCadence.light
    )

    assert updated.max_sequence_index == 1


async def test_a_cadence_never_offers_more_than_the_send_limit(db_session, monkeypatch):
    monkeypatch.setattr(app_settings, "followups_max", 2)
    user_id = await make_user(db_session, "clamp@settings.test")

    updated = await settings_service.update_settings(
        db_session, user_id=user_id, follow_up_cadence=FollowUpCadence.aggressive
    )

    assert updated.max_sequence_index == 2


async def test_updating_twice_replaces_rather_than_duplicates(db_session):
    user_id = await make_user(db_session, "twice@settings.test")

    await settings_service.update_settings(
        db_session, user_id=user_id, follow_up_cadence=FollowUpCadence.light
    )
    second = await settings_service.update_settings(
        db_session, user_id=user_id, follow_up_cadence=FollowUpCadence.aggressive
    )

    assert second.follow_up_cadence == FollowUpCadence.aggressive


async def test_settings_are_scoped_per_user(db_session):
    user_id = await make_user(db_session, "owner@settings.test")
    other_user_id = await make_user(db_session, "other@settings.test")

    await settings_service.update_settings(
        db_session, user_id=user_id, follow_up_cadence=FollowUpCadence.aggressive
    )

    other = await settings_service.get_settings(db_session, user_id=other_user_id)
    assert other.follow_up_cadence == FollowUpCadence.standard
