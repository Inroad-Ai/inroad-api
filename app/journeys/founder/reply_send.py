"""The founder presses Send on an answer: it goes from their own Gmail, through
the same send guard as every outreach email. Nothing here runs by itself, and
the text is never logged."""

from __future__ import annotations

import hashlib
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.db import send_guard as guard_db
from app.journeys.founder import service
from app.journeys.founder.reply_schemas import FounderReplySendIn, FounderReplySentOut
from app.models.outreach_draft import OutreachDraft
from app.pipelines.founder_customers.db import founder_contacts as contacts_db
from app.pipelines.founder_customers.db import founder_scheduled_replies as scheduled_db
from app.pipelines.founder_customers.models.founder_sent_reply import FounderSentReply
from app.schemas.outreach import OutreachChannel
from app.services import outreach_gmail, outreach_scheduling, people_records
from app.services.connectors import connections as connections_service

ANSWERED = "You answered them, so this follow-up was not sent."

_NOT_WAITING = AppError(
    "scheduled_reply_gone", "This answer is no longer waiting to be sent.", status_code=409
)

_NOT_FOUND = AppError(
    "founder_contact_not_found", "This customer has no message yet.", status_code=404
)
_NO_RECIPIENT = AppError(
    "person_has_no_email",
    "No email address for this person yet. Add one on their company first.",
    status_code=409,
)
_GMAIL_NOT_CONNECTED = AppError(
    "gmail_not_connected", "Connect your Gmail on the Integrations page first", status_code=409
)
_ALREADY_SENT = AppError(
    "outreach_already_sent",
    "This answer was already sent. Change it to send another.",
    status_code=409,
)


def reply_subject(subject: str | None, product_name: str) -> str:
    text = " ".join((subject or "").split()) or product_name
    return text if text.casefold().startswith("re:") else f"Re: {text}"


def body_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


async def already_sent(db: AsyncSession, *, user_id: UUID, person_id: UUID, text: str) -> bool:
    existing = await db.scalar(
        select(FounderSentReply.id).where(
            FounderSentReply.user_id == user_id,
            FounderSentReply.person_id == person_id,
            FounderSentReply.body_hash == body_hash(text),
        )
    )
    return existing is not None


async def email_thread(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID
) -> tuple[list[OutreachDraft], OutreachDraft | None, str | None]:
    """The emails to this person in order, the one whose subject the answer
    takes, and the Gmail thread it joins."""
    emails = [
        d
        for d in await outreach_db.list_drafts(
            db, user_id=user_id, person_id=person_id, goal_id=goal_id
        )
        if d.channel == OutreachChannel.email.value
    ]
    emails.sort(key=lambda d: d.sequence_index)
    threaded = [d for d in emails if d.gmail_thread_id]
    first = threaded[0] if threaded else (emails[0] if emails else None)
    return emails, first, threaded[-1].gmail_thread_id if threaded else None


async def send_reply(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    body: FounderReplySendIn,
    scheduled_id: UUID | None = None,
) -> FounderReplySentOut:
    """`scheduled_id` is set when a reply scheduled for later is being sent: it
    goes only if the founder has not cancelled or replaced it."""
    await service._founder_goal(db, user_id=user_id, goal_id=goal_id)
    rows = await contacts_db.list_rows(db, user_id=user_id, goal_id=goal_id, person_id=person_id)
    if not rows:
        raise _NOT_FOUND
    product_name = rows[0][2]
    person = await people_records.get_person(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    people_records.ensure_outreach_open(person)
    if not person.email:
        raise _NO_RECIPIENT

    # Before any lock: refreshing the token commits.
    token = await connections_service.get_valid_oauth_access_token(
        db, user_id=user_id, provider="gmail"
    )
    if token is None:
        raise _GMAIL_NOT_CONNECTED

    person = await people_records.get_person(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id, for_update=True
    )
    people_records.ensure_outreach_open(person)
    if not person.email:
        raise _NO_RECIPIENT
    to = person.email

    _, first, thread_id = await email_thread(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
    subject = reply_subject(first.subject if first else None, product_name)
    text = body.text.strip()

    await guard_db.lock_user_sends(db, user_id=user_id)
    if scheduled_id is not None:
        waiting = await scheduled_db.get(db, user_id=user_id, person_id=person_id)
        if waiting is None or waiting.id != scheduled_id:
            raise _NOT_WAITING
    if await already_sent(db, user_id=user_id, person_id=person_id, text=text):
        raise _ALREADY_SENT
    record = FounderSentReply(
        user_id=user_id,
        goal_id=goal_id,
        person_id=person_id,
        subject=subject,
        body=text,
        body_hash=body_hash(text),
    )

    async def keep_record() -> None:
        db.add(record)
        await db.flush()
        # If Gmail never answers, this is what stays: a reply sent now takes the
        # place of a waiting one, and a scheduled one says it could not be confirmed.
        if scheduled_id is None:
            await scheduled_db.remove(db, user_id=user_id, person_id=person_id)
        else:
            await scheduled_db.set_state(
                db,
                user_id=user_id,
                row_id=scheduled_id,
                values={
                    "scheduled_for": None,
                    "claimed_at": None,
                    "send_error": outreach_scheduling.UNCONFIRMED,
                },
            )

    try:
        sent = await outreach_gmail.send_guarded_reply(
            db,
            access_token=token,
            user_id=user_id,
            goal_id=goal_id,
            to=to,
            email_status=person.email_status,
            subject=subject,
            body=text,
            thread_id=thread_id,
            allow_risky=body.allow_risky,
            before_send=keep_record,
        )
    except AppError as exc:
        # No answer from Gmail: it may have gone, so the record stays and the
        # same text cannot be sent again. A refusal means nothing was sent.
        if exc.code == "gmail_unreachable":
            await db.commit()
        else:
            await db.rollback()
        raise
    record.gmail_thread_id = sent.thread_id
    record.gmail_message_id = sent.message_id
    await scheduled_db.remove(db, user_id=user_id, person_id=person_id)
    # A follow-up still waiting would cross this answer.
    await outreach_db.stop_waiting_sends(db, user_id=user_id, person_id=person_id, reason=ANSWERED)
    await db.commit()
    await db.refresh(record)
    return FounderReplySentOut(to=to, sent_at=record.sent_at, thread_id=sent.thread_id)
