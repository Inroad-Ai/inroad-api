from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.journeys.meet_people.schemas import MeetPeopleIntent
from app.pipelines.meet_people.schemas.meet import Candidate, NearMiss
from app.pipelines.meet_people.schemas.sourcing import SourcingPeopleSearch, SourcingPlan
from app.pipelines.meet_people.services.gates import Known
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
    # The worker's Redis, for progress; None when there is none (tests).
    redis: Any = None

    # Find more starts past the rounds the last run searched, with its plan.
    start_round: int = 0
    find_more: bool = False
    round: int = 0
    plan: SourcingPlan | None = None
    search: SourcingPeopleSearch | None = None
    needs_detail: bool = False
    # Set once the person asks to stop: "keep" or "discard".
    stop: str | None = None
    # Asked of sourcing, worked out once before the first round.
    skip_names: list[str] = Field(default_factory=list)
    skip_domains: list[str] = Field(default_factory=list)
    # Who is already in this goal.
    known: list[Known] = Field(default_factory=list)
    read_domains: list[str] = Field(default_factory=list)
    # This round's people before the checks, then everyone kept so far.
    round_people: list[Candidate] = Field(default_factory=list)
    people: list[Candidate] = Field(default_factory=list)
    candidates_seen: int = 0
    # Dropped narrowly; the best few are saved with the search.
    missed: list[NearMiss] = Field(default_factory=list)
    team_pages_empty: int = 0
    team_pages_failed: int = 0
    removed: dict[str, int] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    usage: dict[str, int] = Field(default_factory=dict)
    refine_options: list[dict[str, Any]] = Field(default_factory=list)
