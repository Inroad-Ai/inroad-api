"""Search by name: pages that may be about the person. Each one waits for
"this is me", and none is ever added together with others."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.profile import ProfileOut

# "needs_details": a name alone matches too many people, so a company or city is needed.
NameSearchStatus = Literal["off", "needs_details", "ready"]


class NameMatch(BaseModel):
    id: UUID
    kind: Literal["linkedin", "github", "x", "page"]
    # What it looks like: "LinkedIn", "Podcast", "Page".
    label: str
    title: str
    url: str
    # Why it was picked: "Mentions Acme".
    reason: str


class NameSearchOut(BaseModel):
    status: NameSearchStatus
    # Exactly what a search sends out, so the screen can say it first.
    sends: list[str] = Field(default_factory=list)
    maybe: list[NameMatch] = Field(default_factory=list)
    confirmed: list[NameMatch] = Field(default_factory=list)


class NameSearchDecisionIn(BaseModel):
    yes: list[UUID] = Field(default_factory=list, max_length=20)
    no: list[UUID] = Field(default_factory=list, max_length=20)


class NameSearchDecisionOut(BaseModel):
    profile: ProfileOut
    search: NameSearchOut
