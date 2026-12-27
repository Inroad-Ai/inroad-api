"""The user's own rules and tone for how a message is written, as a part of a
prompt."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import settings as settings_db

# "like_me" is not here: it adds nothing.
TONE_RULES = {
    "friendly": "Write in a warm, friendly way.",
    "direct": "Be direct: short sentences, the point first.",
    "formal": "Write in a formal, polite way.",
}


def section(rules: list[str], tone: str = "like_me") -> str:
    """Empty with no rules and no tone, so a prompt without them is unchanged."""
    if tone in TONE_RULES:
        rules = [*rules, TONE_RULES[tone]]
    if not rules:
        return ""
    lines = "\n".join(f"- {rule}" for rule in rules)
    return f"\n\n## The sender's own rules for how to write\n{lines}"


async def load(db: AsyncSession, *, user_id: UUID) -> str:
    row = await settings_db.get_settings_by_user_id(db, user_id=user_id)
    return section(list(row.writing_rules or []), row.writing_tone) if row else ""


def after(style: str, rules: str) -> str:
    """The learnt style with the rules after it; the style alone with none."""
    return (style + rules).lstrip() if rules else style


async def add_to(db: AsyncSession, *, user_id: UUID, style: str) -> str:
    return after(style, await load(db, user_id=user_id))
