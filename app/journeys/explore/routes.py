"""/api/explore: the Explore pages, read from our copy of the industries
inroad-sourcing published. HTTP only. Members only: every route needs a
signed-in user, though the data itself is public and not per user."""

from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import EXPLORE_ASK_PER_USER
from app.db.session import get_db
from app.pipelines.industry_explore.schemas.explore import (
    ExploreAskIn,
    ExploreAskOut,
    IndustryList,
    IndustryOut,
    MovingOut,
    PeopleOut,
    PrimerOut,
    ProblemOut,
)
from app.pipelines.industry_explore.services import ask as ask_service
from app.pipelines.industry_explore.services import explore

router = APIRouter(prefix="/api/explore", tags=["explore"])

SLUG = r"^[a-z0-9][a-z0-9-]{0,79}$"
_KIND_PARAM = {"funding": "funding", "hiring": "hiring", "launches": "launch"}


@router.get("", response_model=IndustryList)
async def list_industries(
    _: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> IndustryList:
    return await explore.list_industries(db)


@router.post(
    "/ask",
    response_model=ExploreAskOut,
    dependencies=[Depends(limit_by_user(EXPLORE_ASK_PER_USER))],
)
async def ask(
    body: ExploreAskIn, _: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> ExploreAskOut:
    return await ask_service.ask(db, body.question)


@router.get("/{industry}", response_model=IndustryOut)
async def get_industry(
    industry: str = Path(..., pattern=SLUG),
    _: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> IndustryOut:
    return await explore.get_industry(db, industry)


@router.get("/{industry}/people", response_model=PeopleOut)
async def get_people(
    industry: str = Path(..., pattern=SLUG),
    _: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PeopleOut:
    return await explore.get_people(db, industry)


@router.get("/{industry}/moving", response_model=MovingOut)
async def get_moving(
    industry: str = Path(..., pattern=SLUG),
    kind: Literal["funding", "hiring", "launches"] | None = Query(None),
    before: date | None = Query(None),
    _: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> MovingOut:
    return await explore.get_moving(
        db, industry, kind=_KIND_PARAM[kind] if kind else None, before=before
    )


@router.get("/{industry}/primer", response_model=PrimerOut)
async def get_primer(
    industry: str = Path(..., pattern=SLUG),
    _: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> PrimerOut:
    return await explore.get_primer(db, industry)


@router.get("/{industry}/problems/{problem}", response_model=ProblemOut)
async def get_problem(
    industry: str = Path(..., pattern=SLUG),
    problem: str = Path(..., pattern=SLUG),
    _: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ProblemOut:
    return await explore.get_problem(db, industry, problem)
