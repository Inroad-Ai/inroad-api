"""Outreach draft shapes. DraftedOutreach is what the model returns;
OutreachDraftOut is the row that survives it."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class OutreachChannel(StrEnum):
    email = "email"
    linkedin = "linkedin"


class DraftedOutreach(BaseModel):
    """Both channels come out of one call: they open on the same hook and
    differ only in length and format, so drafting them separately pays for
    the same context twice and lets the two versions drift apart."""

    email_subject: str
    email_body: str
    linkedin_message: str


class OutreachDraftOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    person_id: UUID
    channel: OutreachChannel
    # Null on the linkedin row: a DM has no subject line.
    subject: str | None = None
    body: str
    # Set on a successful send, cleared by any edit or redraft.
    sent_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class OutreachDraftEdit(BaseModel):
    subject: str | None = None
    body: str = Field(min_length=1)


class GmailDraftOut(BaseModel):
    draft_id: str
    message_id: str
    url: str


class GmailSendOut(BaseModel):
    message_id: str
    thread_id: str
