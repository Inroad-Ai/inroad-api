from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _clean_text(value: object) -> object:
    return " ".join(value.split()) if isinstance(value, str) else value


class MeetPeopleIntent(BaseModel):
    """Who a person wants to meet, why, where, and who to leave out."""

    model_config = ConfigDict(extra="forbid")

    who: str = Field(min_length=1, max_length=200)
    why: str = Field(default="", max_length=500)
    where: list[str] = Field(default_factory=list, max_length=5)
    leave_out: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("who", "why", mode="before")
    @classmethod
    def _clean(cls, value: object) -> object:
        return _clean_text(value)

    @field_validator("where", "leave_out", mode="before")
    @classmethod
    def _clean_list(cls, value: object) -> object:
        """Blank items and repeats dropped, each at most 200 characters."""
        if not isinstance(value, list):
            return value
        items: list[object] = []
        seen: set[str] = set()
        for item in value:
            text = _clean_text(item)
            if isinstance(text, str):
                text = text[:200]
                if not text or text.lower() in seen:
                    continue
                seen.add(text.lower())
            items.append(text)
        return items
