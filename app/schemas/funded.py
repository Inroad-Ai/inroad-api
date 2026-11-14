from __future__ import annotations

from datetime import date
from uuid import UUID

from pydantic import BaseModel, Field

from app.schemas.company import RoleMatchOut


class FundingSourceOut(BaseModel):
    """A public report of the round: the company's own page, a filing, news."""

    provider: str
    url: str
    title: str


class FundedRoleOut(BaseModel):
    title: str
    url: str
    # Why the person can work it ("Remote, open to Pakistan (Remote - APAC)").
    fit_reason: str
    match: RoleMatchOut


class FundedCompanyOut(BaseModel):
    domain: str
    company_name: str | None
    stage: str | None
    amount_usd: int | None
    announced_on: date
    sources: list[FundingSourceOut]
    best_role: FundedRoleOut
    fitting_roles: int
    # Investors whose portfolio page lists the company.
    backed_by: list[str] = Field(default_factory=list)
    # Set when the company is already among the person's companies.
    company_id: UUID | None = None


class RecentlyFundedOut(BaseModel):
    items: list[FundedCompanyOut] = Field(default_factory=list)
    # False when sourcing could not be reached; the list is then empty, not "none found".
    available: bool = True
