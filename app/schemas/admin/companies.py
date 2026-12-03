from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class AdminGlobalCompanyItem(BaseModel):
    domain: str
    saved_by_count: int
    last_research_at: datetime | None


class AdminGlobalCompanyPage(BaseModel):
    items: list[AdminGlobalCompanyItem]
    next_cursor: str | None = None


class AdminGlobalCompanyDetail(AdminGlobalCompanyItem):
    sourcing: dict | None = None
