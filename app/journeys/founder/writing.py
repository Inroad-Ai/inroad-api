"""The founder's "How we write" page and changing how one email sounds."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.journeys.founder import service
from app.models.person import Person
from app.outreach_learning import learned
from app.pipelines.founder_customers.db import founder_contacts as contacts_db
from app.pipelines.founder_customers.db import founder_writing as writing_db
from app.pipelines.founder_customers.schemas.writing import (
    FounderLearned,
    FounderSample,
    FounderSampleIn,
    FounderSoundIn,
    FounderSoundOut,
    FounderWritingIn,
    FounderWritingOut,
)
from app.pipelines.founder_customers.services import sound, writing_style
from app.services import model_call, outreach, outreach_founder, people_records
from app.services import profile as profile_service

_NOBODY = AppError(
    "nobody_to_write_to",
    "Write to one of your customers first, then we can try your rules on that email.",
    status_code=409,
)
_NOT_FOUND = AppError(
    "founder_contact_not_found", "This customer has no message yet.", status_code=404
)


def _role(person: Person) -> str:
    return ", ".join(filter(None, [person.title, person.org_name]))


async def _latest_letter(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> FounderSample | None:
    rows = await contacts_db.list_rows(db, user_id=user_id, goal_id=goal_id)
    drafts = await contacts_db.drafts_by_person(
        db, user_id=user_id, goal_id=goal_id, person_ids=[person.id for _, person, _ in rows]
    )
    emails = [
        (draft, person)
        for _, person, _ in rows
        for draft in drafts.get(person.id, [])
        if draft.channel == "email" and draft.sequence_index == 0
    ]
    if not emails:
        return None
    draft, person = max(emails, key=lambda pair: pair[0].created_at)
    return FounderSample(
        person_id=person.id,
        name=person.name,
        role=_role(person),
        subject=draft.subject or "",
        body=draft.body,
    )


async def read(db: AsyncSession, *, user_id: UUID, goal_id: UUID) -> FounderWritingOut:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    rules, tone, never_friday = await writing_style.saved(db, user_id=user_id, goal_id=goal_id)
    edits = await writing_db.edits(db, user_id=user_id, goal_id=goal_id)
    return FounderWritingOut(
        rules=rules,
        tone=tone,
        never_friday=never_friday,
        learned=[
            FounderLearned(before=c.before, after=c.after, times=c.times)
            for c in learned.learned_from(edits)
        ],
        learned_from=len(edits),
        letter=await _latest_letter(db, user_id=user_id, goal_id=goal_id),
    )


async def change(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: FounderWritingIn
) -> FounderWritingOut:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    rules, tone, never_friday = await writing_style.saved(db, user_id=user_id, goal_id=goal_id)
    await writing_db.save(
        db,
        user_id=user_id,
        goal_id=goal_id,
        values={
            "rules": rules if body.rules is None else body.rules,
            "tone": tone if body.tone is None else body.tone.value,
            "never_friday": never_friday if body.never_friday is None else body.never_friday,
        },
    )
    return await read(db, user_id=user_id, goal_id=goal_id)


async def sample(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, body: FounderSampleIn
) -> FounderSample:
    """The same writer and checks as a real email. Nothing is saved."""
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    rules, tone, _ = await writing_style.saved(db, user_id=user_id, goal_id=goal_id)
    section = await writing_style.section(
        db,
        user_id=user_id,
        goal_id=goal_id,
        rules=rules if body.rules is None else body.rules,
        tone=tone if body.tone is None else body.tone.value,
    )
    rows = await contacts_db.list_rows(db, user_id=user_id, goal_id=goal_id)
    profile = await profile_service.get_profile(db, user_id=user_id)
    for _, person, _ in rows:
        if person.do_not_contact:
            continue
        facts = await outreach_founder.facts_for(
            db, user_id=user_id, goal_id=goal_id, person=person, profile=profile
        )
        if facts is None:
            continue
        async with model_call.provider(
            db, user_id=user_id, calls=outreach_founder.MAX_TRIES
        ) as llm:
            drafted = await outreach.write_first_founder_message(llm, facts, rules=section)
        return FounderSample(
            person_id=person.id,
            name=person.name,
            role=_role(person),
            subject=drafted.email_subject,
            body=drafted.email_body,
        )
    raise _NOBODY


async def change_sound(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, body: FounderSoundIn
) -> FounderSoundOut:
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    contact = await contacts_db.get_by_person(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    person = await db.get(Person, person_id) if contact else None
    if person is None:
        raise _NOT_FOUND
    people_records.ensure_not_paused(person)
    changed = await sound.rewrite(
        db,
        user_id=user_id,
        body=body.body,
        sound=body.sound,
        instruction=body.instruction,
        rules=await writing_style.load(db, user_id=user_id, goal_id=goal_id),
    )
    return FounderSoundOut(body=changed)
