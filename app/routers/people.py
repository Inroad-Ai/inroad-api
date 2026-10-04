"""HTTP layer for the people endpoints."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.dossier import PersonRole
from app.schemas.people import (
    PersonCompanyGroupsResponse,
    PersonDetail,
    PersonFilters,
    PersonListResponse,
    PersonOut,
    PersonSort,
    PersonStage,
    PersonStageUpdate,
    PersonSummary,
)
from app.services import people_records as people_records_service

router = APIRouter(prefix="/api/people", tags=["people"])


@router.get("", response_model=PersonListResponse)
async def list_people(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    stage: PersonStage | None = Query(default=None),
    search: str | None = Query(
        default=None,
        max_length=253,
        description="Substring match on name, title or company domain",
    ),
    role: PersonRole | None = Query(default=None),
    company_id: UUID | None = Query(default=None),
    has_email: bool | None = Query(default=None),
    contacted_before: datetime | None = Query(
        default=None, description="Only people first contacted before this time"
    ),
    sort: PersonSort = Query(default=PersonSort.updated_desc),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
) -> PersonListResponse:
    return await people_records_service.list_people(
        db,
        user_id=user_id,
        stage=stage,
        page=page,
        page_size=page_size,
        filters=PersonFilters(search=search, company_id=company_id, has_email=has_email),
        role=role,
        contacted_before=contacted_before,
        sort=sort,
    )


# "summary" and "by-company" are declared before "/{person_id}" so they are not
# read as a person id.
@router.get("/by-company", response_model=PersonCompanyGroupsResponse)
async def list_people_by_company(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    search: str | None = Query(
        default=None,
        max_length=253,
        description="Substring match on name, title or company domain",
    ),
    role: PersonRole | None = Query(default=None),
    company_id: UUID | None = Query(default=None),
    has_email: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=50),
) -> PersonCompanyGroupsResponse:
    return await people_records_service.list_people_by_company(
        db,
        user_id=user_id,
        filters=PersonFilters(search=search, company_id=company_id, has_email=has_email),
        role=role,
        page=page,
        page_size=page_size,
    )


@router.get("/summary", response_model=PersonSummary)
async def get_people_summary(
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    search: str | None = Query(
        default=None,
        max_length=253,
        description="Substring match on name, title or company domain",
    ),
    company_id: UUID | None = Query(default=None),
    has_email: bool | None = Query(default=None),
) -> PersonSummary:
    return await people_records_service.summarize_people(
        db,
        user_id=user_id,
        filters=PersonFilters(search=search, company_id=company_id, has_email=has_email),
    )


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
