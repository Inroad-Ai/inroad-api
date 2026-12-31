from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

SavedKind = Literal[
    "industry",
    "problem",
    "company",
    "product",
    "person",
    "opening",
    "primer",
    "community",
    "finding",
]
Relation = Literal["saved", "followed"]
# Keys name an item in our own pages: a slug, a domain, or a few of them
# joined by ":" (for example "climate-tech:grid-storage").
KEY_PATTERN = r"^[A-Za-z0-9._:~-]{1,200}$"


class SaveIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    # A path in our own app, never another site.
    href: str = Field(min_length=1, max_length=300, pattern=r"^/[^/\\]")
    # The web page it was read on, for something research found.
    source_url: str | None = Field(default=None, max_length=2000, pattern=r"^https?://")
    relation: Relation = "saved"

    @field_validator("title", mode="before")
    @classmethod
    def _clean(cls, value: object) -> object:
        return " ".join(value.split()) if isinstance(value, str) else value


class SavedItemOut(BaseModel):
    kind: SavedKind
    key: str
    relation: Relation
    title: str
    href: str
    source_url: str | None = None
    saved_at: datetime


class SavedList(BaseModel):
    # Newest first, at most the first 500.
    items: list[SavedItemOut]
    # Everything this person saved or follows; more than len(items) when truncated.
    total: int
    truncated: bool
