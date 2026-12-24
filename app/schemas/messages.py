from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class MessageEmail(BaseModel):
    sequence_index: int
    subject: str | None = None
    body: str
    sent_at: datetime | None = None
    scheduled_for: datetime | None = None
    # Why a scheduled email did not go, or why its time moved.
    send_error: str | None = None
    gmail_thread_id: str | None = None


class MessageThread(BaseModel):
    """Everyone the person has written to, with each email in order."""

    person_id: UUID
    person_name: str
    person_title: str | None = None
    person_email: str | None = None
    # None for a person a meet people search found.
    company_name: str | None = None
    stage: str
    outcome: str | None = None
    emails: list[MessageEmail]
    updated_at: datetime


class MessageList(BaseModel):
    items: list[MessageThread]
    # Emails that went out in the last 24 hours, and emails waiting for their send time.
    sent_last_24h: int
    scheduled: int
