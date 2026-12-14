from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class MeetPeopleIntent(BaseModel):
    """Who a person wants to meet, and why."""

    model_config = ConfigDict(extra="forbid")

    who: str = Field(min_length=1, max_length=200)
    why: str = Field(default="", max_length=500)

    @field_validator("who", "why")
    @classmethod
    def _clean(cls, value: str) -> str:
        return " ".join(value.split())
