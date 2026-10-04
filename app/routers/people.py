"""HTTP layer for the people endpoints."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.people import (
    PeopleOverview,
    PersonDetail,
    PersonListResponse,
    PersonOut,
    PersonStage,
    PersonStageUpdate,
)
from app.services import people_records as people_records_service

router = APIRouter(prefix="/api/people", tags=["people"])


@router.get("", response_model=PersonListResponse)
async def list_people(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    stage: PersonStage | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    contacted_before: datetime | None = Query(default=None),
    contacted_only: bool | None = Query(default=None),
) -> PersonListResponse:
    return await people_records_service.list_people(
        db,
        user_id=user_id,
        stage=stage,
        page=page,
        page_size=page_size,
        contacted_before=contacted_before,
        contacted_only=contacted_only,
    )


@router.get("/overview", response_model=PeopleOverview)
async def get_people_overview(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PeopleOverview:
    return await people_records_service.get_overview(db, user_id=user_id)


@router.get("/{person_id}", response_model=PersonDetail)
async def get_person(
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PersonDetail:
    return await people_records_service.get_person_detail(db, user_id=user_id, person_id=person_id)


@router.patch("/{person_id}/stage", response_model=PersonOut)
async def update_person_stage(
    person_id: UUID,
    body: PersonStageUpdate,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PersonOut:
    person = await people_records_service.update_person_stage(
        db, user_id=user_id, person_id=person_id, new_stage=body.stage
    )
    return PersonOut.model_validate(person)


@router.post("/{person_id}/enrich", response_model=PersonOut)
async def enrich_person(
    person_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PersonOut:
    person = await people_records_service.enrich_person(db, user_id=user_id, person_id=person_id)
    return PersonOut.model_validate(person)
