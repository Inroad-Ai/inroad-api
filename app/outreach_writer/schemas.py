from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel


class Angle(StrEnum):
    work = "work"
    pointer = "pointer"
    intro = "intro"


class WriterAnswer(BaseModel):
    """The first three fields are the model's working, asked for before the
    message so it is written from a thought, not from a template. Only the
    subject and message are kept."""

    fact_id: str
    noticed: str
    ask: str
    subject: str
    message: str
