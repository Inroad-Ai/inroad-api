from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.pipelines.meet_people.schemas.meet import Candidate
from app.pipelines.meet_people.schemas.sourcing import SourcingPeopleSearch, SourcingPlan
from app.pipelines.meet_people.services.search_client import PeopleSearchClient


class MeetPeopleState(BaseModel):
    """Holds live objects (session, client): nothing checkpoints this graph."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    db: AsyncSession
    sourcing: PeopleSearchClient
    pipeline_run_id: UUID
    user_id: UUID
    goal_id: UUID
    intent: MeetPeopleIntent

    round: int = 0
    plan: SourcingPlan | None = None
    search: SourcingPeopleSearch | None = None
    needs_detail: bool = False
    # Asked of sourcing, worked out once before round 0.
    skip_names: list[str] = Field(default_factory=list)
    skip_domains: list[str] = Field(default_factory=list)
    # A normalized name already in this goal -> the user turned them down.
    known: dict[str, bool] = Field(default_factory=dict)
    read_domains: list[str] = Field(default_factory=list)
    # This round's people before the checks, then everyone kept so far.
    round_people: list[Candidate] = Field(default_factory=list)
    people: list[Candidate] = Field(default_factory=list)
    candidates_seen: int = 0
    team_pages_empty: int = 0
    removed: dict[str, int] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    usage: dict[str, int] = Field(default_factory=dict)
