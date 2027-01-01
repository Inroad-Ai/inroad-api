"""How well a found customer fits, and the founder's own checks. Worked out by
rules when a run is read (services/fit.py); nothing here comes from a model."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

MAX_CHECKS = 5

# signals: words from its customer type's signals. recent: a dated sentence in
# the last six months. tools: names a tool the product works with. person: a
# named person. reachable: a checked email, a page or a phone. mentions / avoid:
# the founder's own words.
CheckKind = Literal["signals", "recent", "tools", "person", "reachable", "mentions", "avoid"]
# unclear: nothing they said passes a rule, so it is not called a match at all.
FitRating = Literal["strong", "good", "partial", "unclear"]
CheckAnswer = Literal["pass", "fail", "unknown"]

Word = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=60)]


class FounderCheck(BaseModel):
    """One must-have. importance: 1 a little, 2 some, 3 important, 4 very important."""

    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")]
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    kind: CheckKind
    words: list[Word] = Field(default_factory=list, max_length=10)
    importance: int = Field(default=3, ge=1, le=4)

    @model_validator(mode="after")
    def _words_where_needed(self) -> FounderCheck:
        if self.kind in ("mentions", "avoid") and not self.words:
            raise ValueError("this check needs at least one word to look for")
        return self


class CheckResult(BaseModel):
    id: str
    label: str
    result: CheckAnswer
    reason: str
    # The page the reason was read on, when it is one page's own words.
    url: str | None = None


class Fit(BaseModel):
    rating: FitRating
    score: int
    # Why, one short line each, for the founder.
    reasons: list[str] = Field(default_factory=list)


class FounderChecksIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checks: list[FounderCheck] = Field(max_length=MAX_CHECKS)

    @model_validator(mode="after")
    def _own_ids(self) -> FounderChecksIn:
        if len({check.id for check in self.checks}) != len(self.checks):
            raise ValueError("each check needs its own id")
        return self


class CheckPreview(BaseModel):
    """One company, rated by the saved checks and by the ones being tried."""

    rank: int
    name: str
    url: str | None = None
    before: FitRating
    after: FitRating
    # The labels of the tried checks it fails.
    fails: list[str] = Field(default_factory=list)


class CheckTally(BaseModel):
    """How many of the companies pass one of the tried checks."""

    id: str
    passes: int = 0
    fails: int = 0
    unknown: int = 0


class ChecksPreview(BaseModel):
    """Best fit first, by the checks being tried. Nothing is saved."""

    companies: list[CheckPreview]
    checks: list[CheckTally] = Field(default_factory=list)


class FounderChecksOut(BaseModel):
    checks: list[FounderCheck]
    # False while these are still the starting ones.
    saved: bool
