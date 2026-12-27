"""What the founder's reply helper takes and gives back. Nothing is stored."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class FounderReplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    their_message: str = Field(min_length=1, max_length=5000)
    # What the founder wants the reply to say, or what to change in it.
    wish: str | None = Field(default=None, max_length=300)
    # The reply on screen, so "change it" works on that text.
    current_reply: str | None = Field(default=None, max_length=3000)


class ReplyWant(BaseModel):
    ask: str
    # None: the founder's facts do not answer it.
    answer: str | None = None


class ReplyLine(BaseModel):
    text: str
    # The id of the entry in `basis` this line comes from.
    basis: str | None = None


class ReplyBasis(BaseModel):
    id: str
    kind: Literal["product", "company", "sent"]
    title: str
    detail: str
    url: str | None = None


class FounderReply(BaseModel):
    text: str
    # What they want, to finish "<first name> ...", e.g. "asks for a price".
    headline: str | None = None
    wants: list[ReplyWant] = Field(default_factory=list)
    greeting: str | None = None
    lines: list[ReplyLine] = Field(default_factory=list)
    basis: list[ReplyBasis] = Field(default_factory=list)
