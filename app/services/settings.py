from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import settings as settings_db
from app.schemas.settings import FOLLOW_UP_COUNTS, FollowUpCadence, UserSettingsOut

_DEFAULT_CADENCE = FollowUpCadence.standard


def _to_out(cadence: FollowUpCadence) -> UserSettingsOut:
    return UserSettingsOut(follow_up_cadence=cadence, max_sequence_index=FOLLOW_UP_COUNTS[cadence])


async def get_settings(db: AsyncSession, *, user_id: UUID) -> UserSettingsOut:
    """No row needs to exist until the user changes something - a fresh
    account reads as the default cadence rather than requiring a write on
    first GET."""
    row = await settings_db.get_settings_by_user_id(db, user_id=user_id)
    cadence = FollowUpCadence(row.follow_up_cadence) if row else _DEFAULT_CADENCE
    return _to_out(cadence)


async def update_settings(
    db: AsyncSession, *, user_id: UUID, follow_up_cadence: FollowUpCadence
) -> UserSettingsOut:
    row = await settings_db.upsert_settings(
        db, user_id=user_id, follow_up_cadence=follow_up_cadence.value
    )
    return _to_out(FollowUpCadence(row.follow_up_cadence))
