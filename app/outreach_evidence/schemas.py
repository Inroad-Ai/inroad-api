from __future__ import annotations

from datetime import datetime
from enum import IntEnum, StrEnum
from uuid import UUID

from pydantic import BaseModel, Field


class FactKind(StrEnum):
    work = "work"
    bio = "bio"
    page = "page"
    reason = "reason"


class Strength(IntEnum):
    """3 names a specific piece of work, 2 points at one without showing it,
    1 is a generic bio or title line."""

    generic = 1
    pointer = 2
    specific = 3


class EvidenceStatus(StrEnum):
    ready = "ready"
    thin = "thin"
    needs_context = "needs_context"


class Fact(BaseModel):
    id: str
    text: str
    kind: FactKind
    source_url: str | None = None
    seen_at: datetime | None = None
    strength: Strength
    # False for the sender's own reasoning: it may shape the angle but is
    # never stated to the recipient as something read about them.
    quotable: bool = True


class EvidencePack(BaseModel):
    person_id: UUID
    status: EvidenceStatus
    facts: list[Fact] = Field(default_factory=list)
