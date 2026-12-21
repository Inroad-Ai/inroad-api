"""HTTP layer for the people endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import ENRICH_PERSON_PER_USER, PERSON_OUTCOME_PER_USER
from app.db.session import get_db
from app.journeys.job_seeker.scope import current_goal_id, selected_goal_id
from app.schemas.people import (
    PersonDetail,
    PersonEnrichOut,
    PersonListResponse,
    PersonOut,
    PersonOutcomeUpdate,
    PersonStage,
    PersonStageUpdate,
)
from app.services import people_records as people_records_service
from app.services import person_outcomes as person_outcomes_service

router = APIRouter(prefix="/people", tags=["people"])


@router.get("", response_model=PersonListResponse)
async def list_people(
    goal_id: UUID = Depends(current_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    stage: PersonStage | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> PersonListResponse:
    return await people_records_service.list_people(
        db, user_id=user_id, stage=stage, page=page, page_size=page_size, goal_id=goal_id
    )


@router.get("/{person_id}", response_model=PersonDetail)
async def get_person(
    person_id: UUID,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PersonDetail:
    return await people_records_service.get_person_detail(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )


@router.patch("/{person_id}/stage", response_model=PersonOut)
async def update_person_stage(
    person_id: UUID,
    body: PersonStageUpdate,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PersonOut:
    person = await people_records_service.update_person_stage(
        db, user_id=user_id, person_id=person_id, new_stage=body.stage, goal_id=goal_id
    )
    return PersonOut.model_validate(person)


@router.post(
    "/{person_id}/enrich",
    response_model=PersonEnrichOut,
    dependencies=[Depends(limit_by_user(ENRICH_PERSON_PER_USER))],
)
async def enrich_person(
    person_id: UUID,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PersonEnrichOut:
    """Looks the person up with the caller's own connected providers. Counts
    against the monthly lookup cap (429 enrichment_cap_reached once spent).
    `found` is false when nothing new turned up."""
    result = await people_records_service.enrich_person(
        db, user_id=user_id, person_id=person_id, goal_id=goal_id
    )
    person = PersonOut.model_validate(result.person)
    return PersonEnrichOut(**person.model_dump(), found=result.found)


@router.post(
    "/{person_id}/outcome",
    response_model=PersonOut,
    dependencies=[Depends(limit_by_user(PERSON_OUTCOME_PER_USER))],
)
async def set_person_outcome(
    person_id: UUID,
    body: PersonOutcomeUpdate,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PersonOut:
    """Records what happened reaching this person (bounced, wrong_person,
    no_reply), or clears it with null. wrong_person re-picks who to contact
    at the company: refetch the company for the new picks."""
    person = await person_outcomes_service.set_outcome(
        db, user_id=user_id, person_id=person_id, outcome=body.outcome, goal_id=goal_id
    )
    return PersonOut.model_validate(person)
