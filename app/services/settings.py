from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import settings
from app.db import settings as settings_db
from app.models.user_settings import UserSettings
from app.outreach_auto import queue as auto_queue
from app.schemas.settings import (
    FOLLOW_UP_COUNTS,
    FollowUpCadence,
    RoutineOut,
    RoutineUpdate,
    SendingMode,
    UserSettingsOut,
    WritingTone,
)

_DEFAULT_CADENCE = FollowUpCadence.standard
_DEFAULT_ROUTINE_HOUR = 21
_DEFAULT_ROUTINE_LIMIT = 10


_ROUTINE_COLUMNS = {
    "enabled": "routine_enabled",
    "hour": "routine_hour",
    "timezone": "timezone",
    "daily_limit": "routine_daily_limit",
}


def _to_out(row: UserSettings | None) -> UserSettingsOut:
    cadence = FollowUpCadence(row.follow_up_cadence) if row else _DEFAULT_CADENCE
    return UserSettingsOut(
        follow_up_cadence=cadence,
        max_sequence_index=min(FOLLOW_UP_COUNTS[cadence], settings.followups_max),
        opportunity_alerts_enabled=row.opportunity_alerts_enabled if row else False,
        daily_review_enabled=row.daily_review_enabled if row else True,
        sending_mode=SendingMode(row.sending_mode) if row else SendingMode.manual,
        auto_follow_ups=row.auto_follow_ups if row else False,
        routine=RoutineOut(
            enabled=row.routine_enabled if row else False,
            hour=row.routine_hour if row else _DEFAULT_ROUTINE_HOUR,
            timezone=row.timezone if row else "UTC",
            daily_limit=row.routine_daily_limit if row else _DEFAULT_ROUTINE_LIMIT,
        ),
        writing_rules=list(row.writing_rules or []) if row else [],
        writing_tone=WritingTone(row.writing_tone) if row else WritingTone.like_me,
    )


async def get_settings(db: AsyncSession, *, user_id: UUID) -> UserSettingsOut:
    """No row needs to exist until the user changes something - a fresh
    account reads as the defaults rather than requiring a write on first
    GET."""
    return _to_out(await settings_db.get_settings_by_user_id(db, user_id=user_id))


async def update_settings(
    db: AsyncSession,
    *,
    user_id: UUID,
    follow_up_cadence: FollowUpCadence | None = None,
    opportunity_alerts_enabled: bool | None = None,
    daily_review_enabled: bool | None = None,
    sending_mode: SendingMode | None = None,
    auto_follow_ups: bool | None = None,
    routine: RoutineUpdate | None = None,
    writing_rules: list[str] | None = None,
    writing_tone: WritingTone | None = None,
) -> UserSettingsOut:
    """Changes only what is given. Turning opportunity alerts on or off takes
    effect at the next opportunity sync (jobs/sync_opportunities.py)."""
    values: dict[str, Any] = {}
    if follow_up_cadence is not None:
        values["follow_up_cadence"] = follow_up_cadence.value
    if opportunity_alerts_enabled is not None:
        values["opportunity_alerts_enabled"] = opportunity_alerts_enabled
    if daily_review_enabled is not None:
        values["daily_review_enabled"] = daily_review_enabled
    if routine is not None:
        for field, column in _ROUTINE_COLUMNS.items():
            value = getattr(routine, field)
            if value is not None:
                values[column] = value
    if sending_mode is not None:
        values["sending_mode"] = sending_mode.value
    if auto_follow_ups is not None:
        values["auto_follow_ups"] = auto_follow_ups
    if writing_rules is not None:
        values["writing_rules"] = writing_rules
    if writing_tone is not None:
        values["writing_tone"] = writing_tone.value
    if not values:
        return await get_settings(db, user_id=user_id)
    saved = _to_out(await settings_db.upsert_settings(db, user_id=user_id, values=values))
    # Switching off stops what is already queued, not only what comes next.
    if sending_mode is SendingMode.manual:
        await auto_queue.stop_automatic(db, user_id=user_id)
    elif auto_follow_ups is False:
        await auto_queue.stop_automatic(db, user_id=user_id, follow_ups_only=True)
    return saved
