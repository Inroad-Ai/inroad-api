from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.pipelines.founder_customers.schemas.founder import (
    CustomerTypes,
    Exclude,
    FounderProduct,
    FounderProfile,
    Where,
)


class FounderIntent(BaseModel):
    """What a founder goal searches for. The goal is created before the product
    page is filled in, so every part may be missing until then."""

    model_config = ConfigDict(extra="forbid")

    product: FounderProduct | None = None
    customer_types: CustomerTypes = Field(default_factory=list)
    where: Where | None = None
    exclude: Exclude = Field(default_factory=Exclude)

    def missing(self) -> list[str]:
        """The parts a search cannot start without."""
        return [name for name in ("product", "customer_types", "where") if not getattr(self, name)]

    def to_profile(self) -> FounderProfile:
        return FounderProfile.model_validate(self.model_dump())


class FounderProductIn(BaseModel):
    """The whole product as the founder saves it; parts may still be missing."""

    model_config = ConfigDict(extra="forbid")

    intent: FounderIntent = Field(default_factory=FounderIntent)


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
