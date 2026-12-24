from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.journeys.job_seeker.scope import selected_goal_id
from app.outreach_evidence import service
from app.outreach_evidence.schemas import EvidencePack

router = APIRouter(prefix="/people/{person_id}/outreach-evidence", tags=["outreach"])


@router.get("", response_model=EvidencePack)
async def get_evidence_pack(
    person_id: UUID,
    goal_id: UUID = Depends(selected_goal_id),
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> EvidencePack:
    return await service.get_evidence_pack(
        db, user_id=user_id, goal_id=goal_id, person_id=person_id
    )
