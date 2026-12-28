"""How a founder's emails sound. Mounted on the founder outreach router
(outreach_routes.py)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import FOUNDER_WRITE_PER_USER
from app.db.session import get_db
from app.journeys.founder import writing
from app.pipelines.founder_customers.schemas.writing import (
    FounderSample,
    FounderSampleIn,
    FounderSoundIn,
    FounderSoundOut,
    FounderWritingIn,
    FounderWritingOut,
)

router = APIRouter()
_PAID = [Depends(limit_by_user(FOUNDER_WRITE_PER_USER))]


@router.get("/writing", response_model=FounderWritingOut)
async def get_writing(
    goal_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderWritingOut:
    return await writing.read(db, user_id=user_id, goal_id=goal_id)


@router.put("/writing", response_model=FounderWritingOut)
async def put_writing(
    goal_id: UUID,
    body: FounderWritingIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderWritingOut:
    return await writing.change(db, user_id=user_id, goal_id=goal_id, body=body)


@router.post("/writing/sample", response_model=FounderSample, dependencies=_PAID)
async def post_sample(
    goal_id: UUID,
    body: FounderSampleIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderSample:
    return await writing.sample(db, user_id=user_id, goal_id=goal_id, body=body)


@router.post("/outreach/{person_id}/sound", response_model=FounderSoundOut, dependencies=_PAID)
async def post_sound(
    goal_id: UUID,
    person_id: UUID,
    body: FounderSoundIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FounderSoundOut:
    return await writing.change_sound(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id, body=body
    )
