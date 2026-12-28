""" "Found for you": public details about the person, offered one by one. Nothing
reaches the profile until they add it."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.profile import ProfileOut

SuggestionKind = Literal["detail", "project", "experience", "education", "skill"]
# "never": not looked yet. "off": the lookup is switched off on this server.
FoundStatus = Literal["never", "pending", "ready", "failed", "off"]


class FoundItem(BaseModel):
    """A stored list entry, such as one project, with where it was read."""

    kind: Literal["project", "experience", "education", "skill"]
    entry: dict[str, str | None]
    source_name: str
    source_url: str | None = None


class FoundSuggestion(BaseModel):
    id: str
    kind: SuggestionKind
    # The profile field a detail would fill, such as "linkedin_url".
    field: str | None = None
    label: str
    value: str
    detail: str | None = None
    # What the profile says now, when adding this would replace it.
    current: str | None = None
    source_name: str
    source_url: str | None = None


class ProfileFoundOut(BaseModel):
    status: FoundStatus
    checked_at: datetime | None = None
    suggestions: list[FoundSuggestion] = Field(default_factory=list)


class FoundDecisionIn(BaseModel):
    accept: list[str] = Field(default_factory=list, max_length=200)
    dismiss: list[str] = Field(default_factory=list, max_length=200)


class FoundDecisionOut(BaseModel):
    profile: ProfileOut
    found: ProfileFoundOut


class FoundLinkIn(BaseModel):
    url: str = Field(min_length=3, max_length=300)
