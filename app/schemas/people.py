"""Persisted/API-facing shapes for people, same split from schemas/dossier.py
that company.py already has: dossier.Person is one research run's raw find,
this is the row that survives across runs and carries its own pipeline
stage."""

from __future__ import annotations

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
