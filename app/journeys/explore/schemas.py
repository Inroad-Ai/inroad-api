from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ExploreIntent(BaseModel):
    """What an explorer wants to learn about: one industry."""

    model_config = ConfigDict(extra="forbid")

    industry: str = Field(min_length=1, max_length=120)

    @field_validator("industry", mode="before")
    @classmethod
    def _clean(cls, value: object) -> object:
        return " ".join(value.split()) if isinstance(value, str) else value
