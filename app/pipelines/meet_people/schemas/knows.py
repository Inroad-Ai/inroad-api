"""What Introlee knows about the user, and on what ground."""

from __future__ import annotations

from datetime import date as Day
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class KnownItem(BaseModel):
    # Names the profile part, e.g. "location" or "project:1a2b3c4d".
    id: str
    text: str
    # Where it is from, in words.
    source: str
    date: Day | None = None
    link: str | None = None


class Knows(BaseModel):
    told: list[KnownItem] = Field(default_factory=list)
    read: list[KnownItem] = Field(default_factory=list)
    guesses: list[KnownItem] = Field(default_factory=list)
    # Empty parts of the profile that the search or the writer uses.
    questions: list[KnownItem] = Field(default_factory=list)


class GuessAnswerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: Literal["true", "wrong"]
