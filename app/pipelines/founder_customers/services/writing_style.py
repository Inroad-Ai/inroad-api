"""The writing settings of a founder goal as a part of a prompt, and the Friday
rule. Used by every writer of founder emails."""

from __future__ import annotations

from datetime import UTC, datetime, tzinfo
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import settings as settings_db
from app.pipelines.founder_customers.db import founder_writing as writing_db
from app.services import writing_rules

_EXAMPLES = 3
_FRIDAY = 4
# The founder writer asks for a set length; a rule may only make it shorter.
_SHORTER_WINS = "If one of these rules asks for a shorter message, keep to the rule."

QUIET_DAY = AppError(
    "schedule_on_quiet_day",
    "You told us never to write on a Friday. Pick another day, or change it in How we write.",
    status_code=422,
)


async def saved(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> tuple[list[str], str, bool]:
    """(rules, tone, never_friday). Until the goal has its own, the user's."""
    row = await writing_db.get(db, user_id=user_id, goal_id=goal_id)
    if row is not None:
        return list(row.rules or []), row.tone, row.never_friday
    settings = await settings_db.get_settings_by_user_id(db, user_id=user_id)
    if settings is None:
        return [], "like_me", False
    return list(settings.writing_rules or []), settings.writing_tone, False


def _examples(edits: list) -> str:
    if not edits:
        return ""
    pairs = "\n\n".join(f"Drafted: {e.before}\nThey wrote: {e.after}" for e in edits[:_EXAMPLES])
    return (
        "\n\n## How the sender rewrites drafts\n"
        "Follow their wording and tone. Never reuse a fact or number from these examples."
        f"\n\n{pairs}"
    )


async def section(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, rules: list[str], tone: str
) -> str:
    """Empty with nothing to say, so the prompt is then unchanged."""
    text = writing_rules.section(rules, tone)
    if text:
        text += f"\n{_SHORTER_WINS}"
    if tone == "like_me":
        text += _examples(await writing_db.edits(db, user_id=user_id, goal_id=goal_id))
    return text


async def load(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> str:
    rules, tone, _ = await saved(db, user_id=user_id, goal_id=goal_id)
    return await section(db, user_id=user_id, goal_id=goal_id, rules=rules, tone=tone)


def _zone(name: str) -> tzinfo:
    """UTC when the machine has no time zone list or does not know the name."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return UTC


async def is_quiet_day(db: AsyncSession, *, user_id: UUID, goal_id: UUID, at: datetime) -> bool:
    """Whether `at` is a Friday where the user is and the goal says not to write then."""
    row = await writing_db.get(db, user_id=user_id, goal_id=goal_id)
    if row is None or not row.never_friday:
        return False
    settings = await settings_db.get_settings_by_user_id(db, user_id=user_id)
    return at.astimezone(_zone(settings.timezone if settings else "UTC")).weekday() == _FRIDAY
