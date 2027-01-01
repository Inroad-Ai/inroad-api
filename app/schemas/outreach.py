"""Outreach draft shapes. DraftedOutreach is what the model returns;
OutreachDraftOut is the row that survives it."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.outreach_evidence.badge import EvidenceBadge
from app.schemas.pipeline import PipelineRunOut, RunStep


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
    # 0 = initial message, 1..N = follow-up N.
    sequence_index: int = 0
    # Null on the linkedin row: a DM has no subject line.
    subject: str | None = None
    body: str
    # Set on a successful send, cleared by any edit or redraft.
    sent_at: datetime | None = None
    # When the user asked for it to go out; cleared by a send, edit or cancel.
    scheduled_for: datetime | None = None
    # Why a scheduled email did not go, or why its time moved.
    send_error: str | None = None
    created_at: datetime
    updated_at: datetime
    # Saved anyway. "message_too_similar": this email reads almost like one
    # already sent, which mail filters notice.
    warnings: list[str] = Field(default_factory=list)


class OutreachDraftRunResult(PipelineRunOut):
    sequence_index: int = 0
    # Empty until the run completes; a completed draft run always carries
    # both channel rows at the sequence position it drafted.
    drafts: list[OutreachDraftOut] = Field(default_factory=list)
    # What the job is doing, so the page can show it while it waits.
    steps: list[RunStep] = Field(default_factory=list)


class OutreachDraftEdit(BaseModel):
    """A PATCH body. `subject` omitted and `subject: null` mean different
    things - the first leaves the stored subject alone, the second clears it -
    so the service reads `model_fields_set` rather than the value."""

    subject: str | None = None
    body: str = Field(min_length=1)

    @field_validator("body")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        # min_length alone lets "   " through, and a whitespace-only draft is
        # an empty email with a recipient on it.
        if not value.strip():
            raise ValueError("body cannot be blank")
        return value


class GmailDraftOut(BaseModel):
    draft_id: str
    message_id: str
    url: str


class GmailSendOut(BaseModel):
    message_id: str
    thread_id: str


class WaitingDraft(BaseModel):
    """A draft waiting for the person in Review: who, where, and what it says."""

    person_id: UUID
    person_name: str
    person_title: str | None = None
    # None for a person a meet people search found.
    company_id: UUID | None = None
    company_domain: str | None = None
    company_name: str | None = None
    sequence_index: int
    subject: str | None = None
    body: str
    created_at: datetime
    # Where it would go. None when no address is known yet.
    email: str | None = None
    # How much can be said to this person, so a message built on little is easy to spot.
    evidence: EvidenceBadge | None = None


class ReviewQueue(BaseModel):
    items: list[WaitingDraft]


class ScheduleSendIn(BaseModel):
    send_at: datetime


class BatchApproveIn(BaseModel):
    person_ids: list[UUID] = Field(min_length=1, max_length=50)
    sequence_index: int = Field(default=0, ge=0)
    # The first send goes out no sooner than this; omitted means as soon as allowed.
    start_at: datetime | None = None


class BatchSlot(BaseModel):
    person_id: UUID
    send_at: datetime


class BatchSkipped(BaseModel):
    person_id: UUID
    code: str
    message: str


class BatchApproveOut(BaseModel):
    scheduled: list[BatchSlot]
    skipped: list[BatchSkipped]


class ScheduledEmail(BaseModel):
    """An email queued to go out on its own."""

    id: UUID
    person_id: UUID
    person_name: str
    company_name: str | None = None
    email: str | None = None
    sequence_index: int
    subject: str | None = None
    send_at: datetime
    # True when automatic sending queued it, False when the person did.
    automatic: bool
    # The paused or done goal that holds it back. None when it goes at send_at.
    held_by: str | None = None


class ScheduledEmailList(BaseModel):
    items: list[ScheduledEmail]
