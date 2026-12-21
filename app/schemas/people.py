"""Persisted/API-facing shapes for people, same split from schemas/dossier.py
that company.py already has: dossier.Person is one research run's raw find,
this is the row that survives across runs and carries its own pipeline
stage."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.outreach_evidence.badge import EvidenceBadge
from app.schemas.dossier import EmailStatus, PersonRole


class PersonStage(StrEnum):
    found = "found"
    contacted = "contacted"
    replied = "replied"
    closed = "closed"


class PersonOutcomeValue(StrEnum):
    bounced = "bounced"
    wrong_person = "wrong_person"
    no_reply = "no_reply"


class PersonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    # Null for a meet people person (no company in the goal).
    company_id: UUID | None = None
    name: str
    role_category: PersonRole
    title: str | None = None
    email: str | None = None
    linkedin_url: str | None = None
    source: str | None = None
    email_status: EmailStatus | None = None
    email_confidence: int | None = None
    email_provider: str | None = None
    email_checked_at: datetime | None = None
    source_url: str | None = None
    first_found_at: datetime | None = None
    last_seen_at: datetime | None = None
    outcome: PersonOutcomeValue | None = None
    outcome_at: datetime | None = None
    contact_rank: int | None = None
    contact_reason: str | None = None
    contact_fallback: bool = False
    stage: PersonStage
    contacted_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PersonStageUpdate(BaseModel):
    stage: PersonStage


class PersonOutcomeUpdate(BaseModel):
    """null clears the person's current outcome."""

    outcome: PersonOutcomeValue | None


class PersonEnrichOut(PersonOut):
    """The person after a lookup. `found` is false when no connected provider
    had anything new for them (the person comes back unchanged)."""

    found: bool


class PersonListItem(PersonOut):
    """PersonOut plus which company this row belongs to - the contacts
    board spans every company, so each card needs to say whose person this
    is without a second request per row."""

    company_domain: str
    evidence: EvidenceBadge | None = None


class PersonListResponse(BaseModel):
    items: list[PersonListItem]
    page: int
    page_size: int
    total: int


class PersonDetail(PersonOut):
    company_domain: str
    company_homepage_title: str | None = None
