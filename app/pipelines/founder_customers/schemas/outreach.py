"""What the founder's outreach page and drawer read: one customer the founder
chose to write to, with the message state of the person behind it."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field

from app.pipelines.founder_customers.schemas.founder import Customer

ContactStatus = Literal["replied", "contacted", "sent", "scheduled", "draft", "none"]


class ListingCompetitor(BaseModel):
    """A competitor whose own customer page lists the customer."""

    name: str
    website: str
    about: str = ""
    proof_url: str
    quote: str


class CustomerSite(BaseModel):
    """What the customer's home page says, read when the first message is written."""

    url: str
    title: str | None = None
    description: str | None = None
    headings: list[str] = Field(default_factory=list)
    text: str | None = None


class FounderContactOut(BaseModel):
    person_id: UUID
    product_id: UUID
    product_name: str
    customer_key: str
    customer: Customer
    competitors: list[ListingCompetitor]
    site: CustomerSite | None = None
    named_buyer: bool
    name: str
    title: str | None = None
    email: str | None = None
    email_status: str | None = None
    status: ContactStatus
    subject: str | None = None
    body: str | None = None
    sent_at: datetime | None = None
    scheduled_for: datetime | None = None
    contacted_at: datetime | None = None
    # The Gmail conversation the first email went out in, so the page can open it.
    gmail_thread_id: str | None = None


class FounderContactIn(BaseModel):
    run_id: UUID
    rank: int
    # A running search renumbers its customers between reads, so the rank alone
    # cannot say which company the page showed. The company key (as
    # customer_key makes it) picks it exactly; the name is for older pages.
    name: str | None = Field(default=None, max_length=300)
    company_key: str | None = Field(default=None, max_length=2100)


class FounderContactEmailIn(BaseModel):
    email: EmailStr
