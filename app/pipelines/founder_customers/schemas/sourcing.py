"""What inroad-sourcing's customer search is sent and answers."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.pipelines.founder_customers.schemas.facts import Funding
from app.pipelines.founder_customers.schemas.founder import (
    Competitor,
    ContactPerson,
    CustomerKind,
    CustomerType,
    Exclude,
    FounderProduct,
    Investor,
    Proof,
    RuleAnswer,
    SearchTask,
    Where,
)
from app.schemas.sourcing import TERMINAL_STATUSES, SourcingRunError, SourcingRunStatus


class SourcingAlreadyFound(BaseModel):
    """Customers the founder already has from earlier searches, so sourcing
    spends a new search on new ones: companies' websites, and every name."""

    websites: list[str] = Field(default_factory=list, max_length=500)
    names: list[str] = Field(default_factory=list, max_length=500)


class SourcingRule(BaseModel):
    """One of the founder's checks, as a statement sourcing's model answers
    from the customer's own pages."""

    id: str
    text: str
    words: list[str] = Field(default_factory=list)
    within_days: int | None = None


class SourcingKnownCompetitor(BaseModel):
    name: str
    website: str
    about: str = ""


class SourcingCompany(BaseModel):
    """A company an earlier search found and nobody checked."""

    kind: CustomerKind
    name: str
    url: str | None = None
    customer_type: str = ""
    why: str = ""
    proof: list[Proof] = Field(default_factory=list)


class SourcingAsk(BaseModel):
    """What one search is for, next to the product itself."""

    task: SearchTask = "all"
    rules: list[SourcingRule] = Field(default_factory=list)
    known_competitors: list[SourcingKnownCompetitor] = Field(default_factory=list)
    check: list[SourcingCompany] = Field(default_factory=list)


class SourcingCustomerSearchRequest(SourcingAsk):
    """The founder's product brief. The profile's own fields, never the user
    id, the founder's name or contact details."""

    request_id: str = Field(min_length=1, max_length=255)
    product: FounderProduct
    customer_types: list[CustomerType]
    where: Where
    exclude: Exclude
    already_found: SourcingAlreadyFound = Field(default_factory=lambda: SourcingAlreadyFound())

    def to_wire(self) -> dict[str, Any]:
        """A sourcing deployed before SourcingAsk refuses fields it does not
        know, so the ones that say nothing are left out."""
        unused = {name for name in SourcingAsk.model_fields if not getattr(self, name)}
        if self.task == "all":
            unused.add("task")
        return self.model_dump(mode="json", exclude=unused)


class SourcingContactRoute(BaseModel):
    """How to reach a customer, as sourcing found it. Emails are not
    sourcing's: this service adds them with the founder's own keys."""

    model_config = ConfigDict(extra="ignore")

    route: Literal["email", "contact_form", "join_link", "profile", "phone", "none"] = "none"
    person: ContactPerson | None = None
    link: str | None = None
    # The person sourcing chose to write to, and whether anyone was found on
    # the company's site. Sourcing never sends a name or an email here.
    buyer_id: UUID | None = None
    people_found: bool = False


class SourcingFoundWith(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source: str
    query: str


class SourcingFoundCustomer(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: CustomerKind
    name: str
    url: str | None = None
    customer_type: str = ""
    # An early row of a running search (checking) may not have these yet.
    why: str = ""
    rank: int = 0
    proof: list[Proof] = Field(default_factory=list)
    checking: bool = False
    checked: bool = True
    rules: list[RuleAnswer] = Field(default_factory=list)
    found_by: list[str] = Field(default_factory=list)
    found_with: list[SourcingFoundWith] = Field(default_factory=list)
    address: str | None = None
    phone: str | None = None
    contact: SourcingContactRoute = Field(default_factory=SourcingContactRoute)
    staff: int = 0
    funding: Funding | None = None
    tags: list[str] = Field(default_factory=list)


class SourcingCustomerSearch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    request_id: str
    status: SourcingRunStatus
    created_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: SourcingRunError | None = None
    competitors: list[Competitor] = Field(default_factory=list)
    investors: list[Investor] = Field(default_factory=list)
    customers: list[SourcingFoundCustomer] = Field(default_factory=list)
    candidates_seen: int = 0
    removed: dict[str, int] = Field(default_factory=dict)
    usage: dict[str, Any] | None = None
    # Stage by stage, while sourcing still holds it.
    progress: list[dict[str, Any]] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    timings: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES
