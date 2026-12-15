from __future__ import annotations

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
