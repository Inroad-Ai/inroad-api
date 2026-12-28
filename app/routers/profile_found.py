""" "Found for you" on the profile page. The token decides whose profile it is."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.llm.base import BaseLLMProvider
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import PROFILE_LINK_PER_USER, PROFILE_LOOKUP_PER_USER
from app.db.session import get_db
from app.routers.onboarding import get_link_resume_provider, get_link_site_provider
from app.schemas.profile_found import (
    FoundDecisionIn,
    FoundDecisionOut,
    FoundLinkIn,
    ProfileFoundOut,
)
from app.services import profile_found
from app.utils.http_client import get_client, get_public_web_client

router = APIRouter(prefix="/api/profile/found", tags=["profile"])


@router.get("", response_model=ProfileFoundOut)
async def get_found(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> ProfileFoundOut:
    return await profile_found.get(db, user_id=user_id)


@router.post(
    "/refresh",
    response_model=ProfileFoundOut,
    dependencies=[Depends(limit_by_user(PROFILE_LOOKUP_PER_USER))],
)
async def refresh_found(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> ProfileFoundOut:
    return await profile_found.refresh(db, user_id=user_id)


@router.post(
    "/link",
    response_model=ProfileFoundOut,
    dependencies=[Depends(limit_by_user(PROFILE_LINK_PER_USER))],
)
async def add_link(
    body: FoundLinkIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    site_provider: BaseLLMProvider | None = Depends(get_link_site_provider),
    resume_provider: BaseLLMProvider | None = Depends(get_link_resume_provider),
) -> ProfileFoundOut:
    return await profile_found.add_link(
        db,
        user_id=user_id,
        url=body.url,
        github_http=get_client(),
        web_http=get_public_web_client(),
        site_provider=site_provider,
        resume_provider=resume_provider,
    )


@router.post("/decide", response_model=FoundDecisionOut)
async def decide_found(
    body: FoundDecisionIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> FoundDecisionOut:
    return await profile_found.decide(db, user_id=user_id, accept=body.accept, dismiss=body.dismiss)
