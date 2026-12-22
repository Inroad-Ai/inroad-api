from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class GeneralIntent(BaseModel):
    """A goal that fits none of the other paths: what the person wants, and the name
    the router gave this kind of goal ("freelance clients", "a co-founder")."""

    model_config = ConfigDict(extra="forbid")

    what: str = Field(min_length=3, max_length=300)
    kind: str = Field(default="", max_length=60)

    @field_validator("what", "kind", mode="before")
    @classmethod
    def _clean(cls, value: object) -> object:
        return " ".join(value.split()) if isinstance(value, str) else value
