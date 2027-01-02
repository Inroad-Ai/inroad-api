"""What inroad-agents' Outreach Writer works from, and what becomes of the
message it wrote: checked by the same rules as this service's writer, saved on
both channels and, unless a card holds it, handled by the sending mode."""

from __future__ import annotations

import re
from dataclasses import replace
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import credits
from app.core.errors import AppError
from app.db import pipeline_run as pipeline_run_db
from app.outreach_auto import service as auto_send
from app.outreach_learning import service as learning
from app.outreach_writer import checker
from app.outreach_writer.compose import render
from app.outreach_writer.schemas import WriterAnswer
from app.pipelines.founder_customers.services import writing_style
from app.schemas.agents import (
    EarlierMessage,
    OutreachBrief,
    OutreachFact,
    OutreachRecipient,
    OutreachSubmitIn,
    OutreachSubmitted,
)
from app.schemas.outreach import DraftedOutreach, OutreachChannel
from app.services import outreach as outreach_service
from app.services import outreach_founder, writing_rules

# A closing line of its own, the way an email is signed.
_SIGN_OFF = re.compile(
    r"^[ \t]*(?:(?:kind |best )?regards|best|cheers|sincerely|thanks|thank you)[ \t]*,?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


async def _unpaid(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, sequence_index: int
) -> bool:
    """A message written from a chat or a review has no run. One written for a run a person
    started was paid for when that run started."""
    running = await pipeline_run_db.find_active_run(
        db,
        user_id=user_id,
        goal_id=goal_id,
        kind="outreach_draft",
        subject=f"{person_id}:{sequence_index}",
    )
    return running is None


def _rejected(reason: str) -> AppError:
    return AppError("draft_rejected", reason, status_code=422)


async def brief(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int,
    angle: str = "",
) -> OutreachBrief:
    if await _unpaid(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, sequence_index=sequence_index
    ):
        await credits.check(db, user_id=user_id, action="draft")
    writing = await outreach_service.writing_context(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
        angle=angle,
    )
    person, facts, sender, greeting = writing.person, [], writing.prompt_sender, None
    if writing.founder is not None:
        founder = replace(writing.founder, sender="")
        sender, greeting = outreach_founder.sections(founder), founder.greeting
        sender += await writing_style.load(db, user_id=user_id, goal_id=goal_id)
    elif writing.pack is not None:
        facts = [
            OutreachFact(
                id=f.id,
                text=f.text,
                strength=int(f.strength),
                quotable=f.quotable,
                source_url=f.source_url,
            )
            for f in writing.pack.facts
        ]
    return OutreachBrief(
        format="founder" if writing.founder else "message",
        journey=writing.journey,
        recipient=OutreachRecipient(
            name=person.name,
            first_name=(person.name.split() or [person.name])[0],
            title=person.title,
            org=person.org_name,
        ),
        purpose_intro=writing.purpose.intro,
        ask_rules=writing.purpose.ask_rules,
        facts=facts,
        sender=sender,
        # A founder's rules are already in `sender`.
        style=""
        if writing.founder
        else await writing_rules.add_to(
            db, user_id=user_id, style=await learning.style_section(db, user_id=user_id)
        ),
        greeting=greeting,
        earlier=[
            EarlierMessage(sequence_index=d.sequence_index, subject=d.subject, body=d.body)
            for d in sorted(writing.prior, key=lambda d: d.sequence_index)
            if d.channel == OutreachChannel.email.value
        ],
        min_words=checker.MIN_WORDS,
        max_words=checker.MAX_WORDS,
        max_subject_chars=checker.SUBJECT_MAX_CHARS,
    )


async def submit(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int,
    body: OutreachSubmitIn,
) -> OutreachSubmitted:
    """Checked against what this service reads now, never what the writer says it was given."""
    writing = await outreach_service.writing_context(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
        angle=body.angle,
    )
    hold = body.hold
    if writing.founder is not None:
        drafted = _founder_draft(body, writing.sender_name)
        reason = outreach_founder.check(drafted, writing.founder)
    else:
        assert writing.pack is not None
        if _SIGN_OFF.search(body.message):
            raise _rejected("write no greeting or sign-off; both are added for you")
        answer = checker.tidy(
            WriterAnswer(
                fact_id=body.fact_id, noticed="", ask="", subject=body.subject, message=body.message
            )
        )
        reason = checker.check(answer, writing.pack, known=writing.sender_context, job=writing.job)
        # The angle comes from the writer, not the person's profile: what only it
        # supports is never sent without them looking.
        if (
            reason is not None
            and body.angle
            and checker.check(answer, writing.pack, known=writing.prompt_sender) is None
        ):
            reason, hold = None, True
        drafted = render(answer, person_name=writing.person.name, sender_name=writing.sender_name)
    if reason is not None:
        raise _rejected(reason)
    if await _unpaid(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, sequence_index=sequence_index
    ):
        # Saved by the same commit as the message.
        await credits.charge(db, user_id=user_id, action="draft", ref=f"draft:{uuid4()}")
    saved = await outreach_service.save_message(
        db,
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        sequence_index=sequence_index,
        drafted=drafted,
        keep_sent=True,
    )
    # The stored text, opt-out line and all: a card sends exactly what it shows.
    email = next(d for d in saved if d.channel == OutreachChannel.email.value)
    return OutreachSubmitted(
        email_subject=drafted.email_subject,
        email_body=email.body,
        linkedin_message=drafted.linkedin_message,
        sending=await _sending(
            db,
            user_id=user_id,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=sequence_index,
            hold=hold,
        ),
    )


def _founder_draft(body: OutreachSubmitIn, sender_name: str) -> DraftedOutreach:
    """The writer is never given the sender's name, so the sign-off is added here."""
    if not body.linkedin_message:
        raise _rejected("A founder message needs a LinkedIn message too.")
    # Whatever closing the writer put is dropped: the sign-off is always the sender's.
    email = _SIGN_OFF.split(body.message, maxsplit=1)[0].rstrip()
    email = f"{email}\n\nRegards,\n{sender_name}".rstrip()
    tidied = outreach_founder.tidy(
        outreach_founder.FounderDrafted(
            customer_does="",
            customer_need="",
            product_help="",
            email_subject=" ".join(body.subject.split()),
            email_body=email,
            linkedin_message=body.linkedin_message.strip(),
        )
    )
    return DraftedOutreach(
        email_subject=tidied.email_subject,
        email_body=tidied.email_body,
        linkedin_message=tidied.linkedin_message,
    )


async def _sending(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int,
    hold: bool,
) -> str:
    if hold:
        return "held"
    if sequence_index != 0:
        return await auto_send.consider_follow_up(
            db,
            user_id=user_id,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=sequence_index,
        )
    return await auto_send.consider_first_message(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
