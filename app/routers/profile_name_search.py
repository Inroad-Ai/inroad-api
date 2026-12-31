"""Search by name on the profile page. The token decides whose name is searched."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.db.session import get_db
from app.schemas.profile_name_search import (
    NameSearchDecisionIn,
    NameSearchDecisionOut,
    NameSearchOut,
)
from app.services import profile_name_search
from app.utils.http_client import get_client

router = APIRouter(prefix="/api/profile/name-search", tags=["profile"])


@router.get("", response_model=NameSearchOut)
async def get_name_search(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> NameSearchOut:
    return await profile_name_search.get(db, user_id=user_id)


@router.post("", response_model=NameSearchOut)
async def run_name_search(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> NameSearchOut:
    return await profile_name_search.search(db, user_id=user_id, http=get_client())


@router.post("/decide", response_model=NameSearchDecisionOut)
async def decide_name_search(
    body: NameSearchDecisionIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> NameSearchDecisionOut:
    return await profile_name_search.decide(db, user_id=user_id, yes=body.yes, no=body.no)
