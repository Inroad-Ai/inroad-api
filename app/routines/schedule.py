from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# One night's run covers the whole routine hour; this keeps the cron's four
# ticks in that hour from running it again.
MIN_GAP = timedelta(hours=20)


def is_due(*, now: datetime, timezone: str, hour: int, last_run_at: datetime | None) -> bool:
    """True when it is the person's routine hour where they are and the last
    run was not within MIN_GAP. An unknown zone is never due."""
    try:
        local = now.astimezone(ZoneInfo(timezone))
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    if local.hour != hour:
        return False
    return last_run_at is None or now - last_run_at >= MIN_GAP
