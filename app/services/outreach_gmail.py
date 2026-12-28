"""Putting an already-drafted outreach email into the sender's own Gmail, as
a draft or as a sent message. Kept out of services/outreach.py, which writes
drafts with an LLM - this one only moves an existing draft somewhere else.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.schemas.outreach import OutreachChannel
from app.services import people_records, send_guard
from app.services.connectors import connections as connections_service
from app.services.connectors import gmail_api
from app.services.connectors.gmail_api import GmailSend

_GMAIL_NOT_CONNECTED = AppError(
    "gmail_not_connected",
    "Connect your Gmail on the Integrations page first",
    status_code=409,
)
_NO_EMAIL_DRAFT = AppError(
    "outreach_draft_not_found",
    "Draft the outreach for this person first",
    status_code=409,
)
_ALREADY_SENT = AppError(
    "outreach_already_sent",
    "This draft has already been sent. Edit it or draft again to send a new version.",
    status_code=409,
)
_NO_RECIPIENT = AppError(
    "person_has_no_email",
    "No email address for this person yet. Try Find contact info first.",
    status_code=409,
)


@dataclass
class CreatedDraft:
    draft_id: str
    message_id: str
    url: str


@dataclass
class _Outgoing:
    access_token: str
    to: str
    subject: str
    body: str
    sent_at: datetime | None
    # The earlier sent step's thread, so a follow-up lands in it.
    thread_id: str | None = None
    # How far the address is trusted (services/email_trust.py).
    email_status: str | None = None


async def _resolve(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, sequence_index: int = 0
) -> _Outgoing:
    """Everything both paths need, and every reason either refuses. Shared so
    a send can't end up with a looser precondition than a draft.

    Checked unlocked first, before anything reaches Gmail: a closed or
    email-less contact should fail with its own error, not get shadowed by
    an unrelated "Gmail not connected" from a token refresh that didn't need
    to run. Re-checked again after the lock below, since the unlocked read
    can't rule out a stage change racing the request.

    Token refresh itself also has to happen before the person row is
    locked: a refresh commits (connections_service.save_oauth_connection),
    and committing while holding the person's FOR UPDATE lock would release
    it early, reopening the double-send window the lock exists to close."""
    precheck = await people_records.get_person(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    people_records.ensure_outreach_open(precheck)
    if not precheck.email:
        raise _NO_RECIPIENT

    access_token = await connections_service.get_valid_oauth_access_token(
        db, user_id=user_id, provider="gmail"
    )
    if access_token is None:
        raise _GMAIL_NOT_CONNECTED

    person = await people_records.get_person(
        db, user_id=user_id, person_id=person_id, for_update=True, goal_id=goal_id
    )
    people_records.ensure_outreach_open(person)
    if not person.email:
        raise _NO_RECIPIENT

    drafts = await outreach_db.list_drafts(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    email_draft = next(
        (
            draft
            for draft in drafts
            if draft.channel == OutreachChannel.email.value
            and draft.sequence_index == sequence_index
        ),
        None,
    )
    if email_draft is None:
        raise _NO_EMAIL_DRAFT

    earlier = [
        d.gmail_thread_id
        for d in drafts
        if d.channel == OutreachChannel.email.value
        and d.sequence_index < sequence_index
        and d.gmail_thread_id
    ]
    return _Outgoing(
        access_token=access_token,
        to=person.email,
        subject=email_draft.subject or "",
        body=email_draft.body,
        sent_at=email_draft.sent_at,
        thread_id=earlier[-1] if earlier else None,
        email_status=person.email_status,
    )


async def create_gmail_draft(
    db: AsyncSession, *, user_id: UUID, goal_id: UUID, person_id: UUID, sequence_index: int = 0
) -> CreatedDraft:
    """Creates a draft, never sends."""
    outgoing = await _resolve(
        db, user_id=user_id, person_id=person_id, sequence_index=sequence_index, goal_id=goal_id
    )
    await send_guard.check_not_blocked(db, user_id=user_id, email=outgoing.to)
    draft = await gmail_api.create_draft(
        outgoing.access_token, to=outgoing.to, subject=outgoing.subject, body=outgoing.body
    )
    account = await gmail_api.mailbox_address(outgoing.access_token)
    return CreatedDraft(
        draft_id=draft.draft_id,
        message_id=draft.message_id,
        url=gmail_api.draft_url(draft.message_id, account),
    )


async def send_outreach_email(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int = 0,
    allow_risky: bool = False,
) -> GmailSend:
    """Sends the saved draft, as the user, from their own mailbox. The
    person's stage is deliberately left alone: moving the pipeline is a
    decision the user makes on the board, not a side effect of this call
    (see inroad-docs docs/architecture/outreach.md)."""
    outgoing = await _resolve(
        db, user_id=user_id, person_id=person_id, sequence_index=sequence_index, goal_id=goal_id
    )
    # The client disables Send after a success, but that state dies with a
    # page reload and a sent email cannot be recalled, so the refusal lives
    # here rather than in the UI.
    if outgoing.sent_at is not None:
        raise _ALREADY_SENT

    ledger_id = await send_guard.check_and_record(
        db,
        user_id=user_id,
        goal_id=goal_id,
        email=outgoing.to,
        email_status=outgoing.email_status,
        body=outgoing.body,
        sequence_index=sequence_index,
        allow_risky=allow_risky,
    )

    # Marked before the call, not after. If the response is lost in transit
    # the message may still have gone out, and a retry would put a second
    # copy in someone's inbox - which nothing can undo. A refusal Gmail
    # actually answered with is different: nothing was sent, so the guard is
    # released and the user can try again.
    await outreach_db.mark_sent(
        db,
        user_id=user_id,
        person_id=person_id,
        channel=OutreachChannel.email.value,
        sequence_index=sequence_index,
        commit=False,
        goal_id=goal_id,
    )
    try:
        sent = await gmail_api.send_message(
            outgoing.access_token,
            to=outgoing.to,
            subject=outgoing.subject,
            body=outgoing.body,
            thread_id=outgoing.thread_id,
        )
        await outreach_db.set_gmail_ids(
            db,
            user_id=user_id,
            goal_id=goal_id,
            person_id=person_id,
            sequence_index=sequence_index,
            thread_id=sent.thread_id,
            message_id=sent.message_id,
        )
        await db.commit()
        return sent
    except AppError as exc:
        if exc.code != "gmail_unreachable":
            await send_guard.release(db, user_id=user_id, ledger_id=ledger_id)
            await outreach_db.clear_sent(
                db,
                user_id=user_id,
                person_id=person_id,
                channel=OutreachChannel.email.value,
                sequence_index=sequence_index,
                commit=False,
                goal_id=goal_id,
            )
        await db.commit()
        raise


async def send_guarded_reply(
    db: AsyncSession,
    *,
    access_token: str,
    user_id: UUID,
    goal_id: UUID,
    to: str,
    email_status: str | None,
    subject: str,
    body: str,
    thread_id: str | None,
    allow_risky: bool,
    before_send: Callable[[], Awaitable[None]],
) -> GmailSend:
    """A founder's answer in an existing thread, behind the same guard as
    `send_outreach_email`. `before_send` writes the caller's record of the send
    before Gmail is called, for the same lost-response reason as there. The
    caller commits or rolls back."""
    await send_guard.check_and_record(
        db,
        user_id=user_id,
        goal_id=goal_id,
        email=to,
        email_status=email_status,
        body=body,
        allow_risky=allow_risky,
    )
    await before_send()
    return await gmail_api.send_message(
        access_token, to=to, subject=subject, body=body, thread_id=thread_id
    )


async def check_sendable(
    db: AsyncSession,
    *,
    user_id: UUID,
    goal_id: UUID,
    person_id: UUID,
    sequence_index: int = 0,
    allow_risky: bool = False,
    send_at: datetime | None = None,
) -> None:
    """Raises every refusal already known for a send at `send_at`, without
    sending. The daily cap and the gap are left to the send, which waits for
    them. The person row lock _resolve takes is released by the caller's next
    commit."""
    outgoing = await _resolve(
        db, user_id=user_id, person_id=person_id, sequence_index=sequence_index, goal_id=goal_id
    )
    if outgoing.sent_at is not None:
        raise _ALREADY_SENT
    send_guard.check_message(
        email_status=outgoing.email_status,
        body=outgoing.body,
        sequence_index=sequence_index,
        allow_risky=allow_risky,
    )
    await send_guard.check_recipient(
        db,
        user_id=user_id,
        goal_id=goal_id,
        email=outgoing.to,
        now=send_at or datetime.now(UTC),
    )
