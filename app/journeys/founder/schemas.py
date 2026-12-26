from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.pipelines.founder_customers.schemas.founder import (
    CustomerTypes,
    Exclude,
    FounderProduct,
    FounderProfile,
    NotAFit,
    NotAFitReason,
    Where,
)

# The reasons that name a kind of company the search can leave out altogether.
KIND_OF_REASON = {
    "too_big": "giants",
    "chain": "chains",
    "agency": "agencies",
    "competitor": "competitors",
    "government": "government",
}
MAX_LEFT_OUT = 100


class FounderIntent(BaseModel):
    """What a founder goal searches for. The goal is created before the product
    page is filled in, so every part may be missing until then."""

    model_config = ConfigDict(extra="forbid")

    product: FounderProduct | None = None
    customer_types: CustomerTypes = Field(default_factory=list)
    where: Where | None = None
    exclude: Exclude = Field(default_factory=Exclude)
    # Set only through the not-a-fit routes; saving the product keeps it.
    not_a_fit: list[NotAFit] = Field(default_factory=list, max_length=MAX_LEFT_OUT)

    def missing(self) -> list[str]:
        """The parts a search cannot start without."""
        return [name for name in ("product", "customer_types", "where") if not getattr(self, name)]

    def to_profile(self) -> FounderProfile:
        data = self.model_dump(exclude={"not_a_fit"})
        names = [left.name for left in self.not_a_fit] + self.exclude.companies
        data["exclude"]["companies"] = list(dict.fromkeys(names))[:MAX_LEFT_OUT]
        return FounderProfile.model_validate(data)


class FounderProductIn(BaseModel):
    """The whole product as the founder saves it; parts may still be missing."""

    model_config = ConfigDict(extra="forbid")

    intent: FounderIntent = Field(default_factory=FounderIntent)


class NotAFitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    reason: NotAFitReason
    # Also leave out every company of the kind the reason names, from the next search on.
    leave_out_kind: bool = False


class FounderProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    goal_id: UUID
    intent: FounderIntent
    brief_requested_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class FounderProductListOut(BaseModel):
    items: list[FounderProductOut]
    max_products: int
