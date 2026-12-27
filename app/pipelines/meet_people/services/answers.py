"""What a person answered and the reply to it, kept so both are there after a
reload. Private: neither text is ever logged."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.person import Person
from app.pipelines.meet_people.db import answers as answers_db
from app.pipelines.meet_people.schemas.conversations import AnswerIn
from app.schemas.people import PersonStage
from app.services import people_records

_NO_ANSWER = AppError("answer_not_found", "Paste their answer first.", status_code=404)
# Stages from which a pasted answer moves them to answered.
_WAITING = (PersonStage.found.value, PersonStage.contacted.value)


async def keep(db: AsyncSession, *, person: Person, their_text: str, draft: str | None) -> None:
    """The same message pasted again keeps the time it was first pasted."""
    values: dict[str, Any] = {"their_text": their_text, "draft": draft}
    held = await answers_db.get_answer(db, user_id=person.user_id, person_id=person.id)
    if held is None or held.their_text != their_text:
        values["received_at"] = datetime.now(UTC)
    await answers_db.upsert_answer(db, user_id=person.user_id, person_id=person.id, values=values)
    await db.commit()


async def change(db: AsyncSession, *, person: Person, body: AnswerIn) -> None:
    """Saves without a model call. A pasted answer marks them as answered, the
    same way as the board does. A new message drops the reply to the old one."""
    held = await answers_db.get_answer(db, user_id=person.user_id, person_id=person.id)
    their_text = body.their_text or (held.their_text if held else None)
    if their_text is None:
        raise _NO_ANSWER
    if "draft" in body.model_fields_set:
        draft = (body.draft or "").strip() or None
    else:
        draft = held.draft if held and held.their_text == their_text else None
    await keep(db, person=person, their_text=their_text, draft=draft)
    if body.their_text and person.stage in _WAITING:
        await people_records.update_person_stage(
            db,
            user_id=person.user_id,
            goal_id=person.goal_id,
            person_id=person.id,
            new_stage=PersonStage.replied,
        )


async def remove(db: AsyncSession, *, person: Person) -> None:
    """Removes the saved texts; where they are on the board stays."""
    await answers_db.delete_answer(db, user_id=person.user_id, person_id=person.id)
    await db.commit()
