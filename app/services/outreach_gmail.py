"""Pushing an already-drafted outreach email into the sender's own Gmail.
Kept out of services/outreach.py, which writes drafts with an LLM - this
one only moves an existing draft somewhere else.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.db import outreach as outreach_db
from app.schemas.outreach import OutreachChannel
from app.services import people_records
from app.services.connectors import connections as connections_service
from app.services.connectors import gmail_drafts
from app.services.connectors.gmail_drafts import GmailDraft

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
_NO_RECIPIENT = AppError(
    "person_has_no_email",
    "No email address for this person yet. Try Find contact info first.",
    status_code=409,
)


async def create_gmail_draft(db: AsyncSession, *, user_id: UUID, person_id: UUID) -> GmailDraft:
    """Creates a draft, never sends. The person's stage is left alone for
    the same reason: a draft sitting in Gmail is not contact, and stamping
    contacted_at here would mean the pipeline lies about who has heard from
    the user."""
    person = await people_records.get_person(db, user_id=user_id, person_id=person_id)
    if not person.email:
        raise _NO_RECIPIENT

    drafts = await outreach_db.list_drafts(db, user_id=user_id, person_id=person_id)
    email_draft = next(
        (draft for draft in drafts if draft.channel == OutreachChannel.email.value), None
    )
    if email_draft is None:
        raise _NO_EMAIL_DRAFT

    access_token = await connections_service.get_valid_oauth_access_token(
        db, user_id=user_id, provider="gmail"
    )
    if access_token is None:
        raise _GMAIL_NOT_CONNECTED

    return await gmail_drafts.create_draft(
        access_token,
        to=person.email,
        subject=email_draft.subject or "",
        body=email_draft.body,
    )
