"""HTTP layer for research history. Running research and saving it now
happen together through POST /api/companies/research."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends

from app.core.auth import require_user_id
from app.schemas.dossier import CompanyDossier
from app.services.research import get_recent_history

router = APIRouter(prefix="/api/research", tags=["research"])


@router.get("/history", response_model=list[CompanyDossier])
async def research_history(
    user_id: UUID = Depends(require_user_id),
) -> list[CompanyDossier]:
    return get_recent_history(user_id)
