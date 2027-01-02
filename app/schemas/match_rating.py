from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RatingVerdict(StrEnum):
    up = "up"
    down = "down"


class RatingReason(StrEnum):
    wrong_stack = "wrong_stack"
    wrong_location = "wrong_location"
    too_senior = "too_senior"
    too_junior = "too_junior"
    wrong_role = "wrong_role"
    not_this_company = "not_this_company"


class RatingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A fitting role's key; empty rates the company itself.
    role_key: str = Field(default="", max_length=64)
    verdict: RatingVerdict
    reasons: list[RatingReason] = Field(default_factory=list, max_length=len(RatingReason))

    @model_validator(mode="after")
    def _reasons_only_when_down(self) -> RatingIn:
        if self.verdict is RatingVerdict.up and self.reasons:
            raise ValueError("reasons go with a not-for-me rating only")
        self.reasons = list(dict.fromkeys(self.reasons))
        return self


class RatingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    role_key: str
    role_title: str | None = None
    role_url: str | None = None
    verdict: RatingVerdict
    reasons: list[RatingReason] = Field(default_factory=list)
    updated_at: datetime


class LearnedItem(BaseModel):
    # skill, family, country, workplace, level or company.
    kind: str
    label: str
    # How many ratings it rests on; None for a company the person passed on.
    evidence: int | None = None


class LearningOut(BaseModel):
    """What Introlee has learned from the person's ratings, for Settings."""

    ratings: int = 0
    rated_down: int = 0
    showing_fewer: list[LearnedItem] = Field(default_factory=list)
    showing_more: list[LearnedItem] = Field(default_factory=list)
    # True while the latest ratings have not been learned from yet.
    updating: bool = False
