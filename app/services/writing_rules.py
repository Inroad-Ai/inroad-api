"""The user's own rules for how a message is written, as a part of a prompt."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import settings as settings_db


def section(rules: list[str]) -> str:
    """Empty with no rules, so a prompt without them is unchanged."""
    if not rules:
        return ""
    lines = "\n".join(f"- {rule}" for rule in rules)
    return f"\n\n## The sender's own rules for how to write\n{lines}"


async def load(db: AsyncSession, *, user_id: UUID) -> str:
    row = await settings_db.get_settings_by_user_id(db, user_id=user_id)
    return section(list(row.writing_rules or [])) if row else ""


async def add_to(db: AsyncSession, *, user_id: UUID, style: str) -> str:
    """The learnt style with the rules after it; the style alone with none."""
    rules = await load(db, user_id=user_id)
    return (style + rules).lstrip() if rules else style
