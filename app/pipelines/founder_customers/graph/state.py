from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.founder_customers.schemas.founder import FounderProfile, FounderResultBody
from app.pipelines.founder_customers.schemas.sourcing import SourcingCustomerSearch
from app.pipelines.founder_customers.services.search_client import CustomerSearchClient


class FounderCustomersState(BaseModel):
    """Holds live objects (session, client), like CompanyMatchState: nothing
    checkpoints this graph, so it need not be serializable."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    db: AsyncSession
    sourcing: CustomerSearchClient
    pipeline_run_id: UUID
    user_id: UUID
    profile: FounderProfile

    search: SourcingCustomerSearch | None = None
    result: FounderResultBody | None = None
