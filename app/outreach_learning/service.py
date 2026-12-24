from __future__ import annotations

from difflib import SequenceMatcher
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.outreach_learning import db

# Below this ratio the person rewrote the draft, not just fixed a word.
_REWRITTEN_BELOW = 0.9
_EXAMPLES = 3
_MAX_CHARS = 500


def _words(text: str) -> str:
    return " ".join(text.split())


async def record_edit(
    session: AsyncSession,
    *,
    user_id: UUID,
    person_id: UUID,
    sequence_index: int,
    before: str,
    after: str,
) -> None:
    """Keeps the pair when the person changed the wording enough to learn from."""
    if (
        not before.strip()
        or not after.strip()
        or SequenceMatcher(None, before, after).ratio() >= _REWRITTEN_BELOW
    ):
        return
    await db.add_edit(
        session,
        user_id=user_id,
        person_id=person_id,
        sequence_index=sequence_index,
        before=_words(before)[:_MAX_CHARS],
        after=_words(after)[:_MAX_CHARS],
    )


async def style_section(session: AsyncSession, *, user_id: UUID) -> str:
    """Earlier drafts next to how the person rewrote them, or nothing yet."""
    edits = await db.recent_edits(session, user_id=user_id, limit=_EXAMPLES)
    if not edits:
        return ""
    pairs = "\n\n".join(f"Drafted: {e.before}\nThey wrote: {e.after}" for e in edits)
    return (
        "## How the sender rewrites drafts\n"
        "Follow their wording, length and tone. Never reuse a fact or number from these "
        "examples.\n\n" + pairs
    )
