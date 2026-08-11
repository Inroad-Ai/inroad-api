"""Response and query shapes for the companies endpoints."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class CompanyStage(str, Enum):
    researched = "researched"
    contacted = "contacted"
    responded = "responded"
    interviewing = "interviewing"
    closed = "closed"
    rejected = "rejected"


class CompanySort(str, Enum):
    updated_desc = "updated_desc"
    updated_asc = "updated_asc"
    created_desc = "created_desc"
    created_asc = "created_asc"
    domain_asc = "domain_asc"
    domain_desc = "domain_desc"


class CompanyOut(BaseModel):
    id: UUID
    domain: str
    homepage_url: Optional[str] = None
    homepage_title: Optional[str] = None
    homepage_description: Optional[str] = None
    is_hiring: Optional[bool] = None
    # None means "could not determine", distinct from 0. Never coerce.
    open_roles: Optional[int] = None
    hiring_source: Optional[str] = None
    careers_url: Optional[str] = None
    sample_roles: list[str] = Field(default_factory=list)
    stage: CompanyStage
    contacted_at: Optional[datetime] = None
    notes: Optional[str] = None
    created_at: datetime
    # Doubles as "last researched": every research run touches the company
    # row it belongs to, so this tracks the same moment as the newest
    # research_runs.created_at without a per-row join on the list endpoint.
    updated_at: datetime


class CompanyListResponse(BaseModel):
    items: list[CompanyOut]
    page: int
    page_size: int
    total: int
