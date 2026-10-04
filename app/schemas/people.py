"""Persisted/API-facing shapes for people, same split from schemas/dossier.py
that company.py already has: dossier.Person is one research run's raw find,
this is the row that survives across runs and carries its own pipeline
stage."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.schemas.dossier import PersonRole


class PersonStage(StrEnum):
    found = "found"
    contacted = "contacted"
    replied = "replied"
    closed = "closed"


class PersonSort(StrEnum):
    updated_desc = "updated_desc"
    updated_asc = "updated_asc"
    name_asc = "name_asc"
    name_desc = "name_desc"
    contacted_asc = "contacted_asc"


@dataclass(frozen=True)
class PersonFilters:
    """The narrowing every people query shares: free text, one company, and
    whether an email is known. Kept apart from stage/role so the summary
    counts can honour these without a selected chip zeroing out the others."""

    search: str | None = None
    company_id: UUID | None = None
    has_email: bool | None = None


class PersonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    company_id: UUID
    name: str
    role_category: PersonRole
    title: str | None = None
    email: str | None = None
    linkedin_url: str | None = None
    source: str | None = None
    stage: PersonStage
    contacted_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PersonStageUpdate(BaseModel):
    stage: PersonStage


class PersonListItem(PersonOut):
    """PersonOut plus which company this row belongs to - the contacts
    board spans every company, so each card needs to say whose person this
    is without a second request per row."""

    company_domain: str


class PersonListResponse(BaseModel):
    items: list[PersonListItem]
    page: int
    page_size: int
    total: int


class PersonSummary(BaseModel):
    """Head counts for the filter chips. Every role and stage is present,
    zeros included, so a chip never disappears when its count drops to 0."""

    by_role: dict[PersonRole, int]
    by_stage: dict[PersonStage, int]


class PersonDetail(PersonOut):
    company_domain: str
    company_homepage_title: str | None = None
