"""HTTP layer for the people endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.people import PersonOut, PersonStageUpdate
from app.services import people_records as people_records_service

router = APIRouter(prefix="/api/people", tags=["people"])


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
