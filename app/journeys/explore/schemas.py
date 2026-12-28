from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ExploreIntent(BaseModel):
    """What an explorer wants to learn about: one industry, plus the optional
    parts we read from their opening sentence. The parts are our guess and the
    person edits them, so they stay optional and old goals still load."""

    model_config = ConfigDict(extra="forbid")

    industry: str = Field(min_length=1, max_length=120)
    question: str | None = Field(default=None, max_length=300)
    you_are: str | None = Field(default=None, max_length=120)
    where: str | None = Field(default=None, max_length=120)
    growing: str | None = Field(default=None, max_length=300)

    @field_validator("industry", mode="before")
    @classmethod
    def _clean(cls, value: object) -> object:
        return " ".join(value.split()) if isinstance(value, str) else value

    @field_validator("question", "you_are", "where", "growing", mode="before")
    @classmethod
    def _clean_optional(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        return " ".join(value.split()) or None
