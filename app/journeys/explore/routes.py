"""/api/explore: the Explore pages, read from our copy of the industries
inroad-sourcing published. HTTP only. Members only: every route needs a
signed-in user, though the data itself is public and not per user."""

from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import (
    EXPLORE_ASK_PER_USER,
    EXPLORE_INDUSTRY_ASK_PER_USER,
    EXPLORE_SENTENCE_PER_USER,
)
from app.db.session import get_db
from app.pipelines.industry_explore.schemas.explore import (
    ExploreAskIn,
    ExploreAskOut,
    ExploreSearchList,
    FeedOut,
    IndustryAskIn,
    IndustryAskOut,
    IndustryChangesOut,
    IndustryList,
    IndustryOut,
    MovingOut,
    PeopleOut,
    PrimerOut,
    ProblemOut,
    ReadSentenceIn,
    ReadSentenceOut,
    RelatedList,
)
from app.pipelines.industry_explore.services import ask as ask_service
from app.pipelines.industry_explore.services import explore, industry_requests
from app.pipelines.industry_explore.services import feed as feed_service
from app.pipelines.industry_explore.services import related as related_service
from app.pipelines.industry_explore.services import sentence as sentence_service

router = APIRouter(prefix="/api/explore", tags=["explore"])

SLUG = r"^[a-z0-9][a-z0-9-]{0,79}$"
_KIND_PARAM = {"funding": "funding", "hiring": "hiring", "launches": "launch"}


@router.get("", response_model=IndustryList)
async def list_industries(
    limit: int = Query(explore.INDUSTRY_PAGE, ge=1, le=explore.INDUSTRY_PAGE_MAX),
    offset: int = Query(0, ge=0),
    _: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> IndustryList:
    return await explore.list_industries(db, limit=limit, offset=offset)


@router.post(
    "/ask",
    response_model=ExploreAskOut,
    dependencies=[Depends(limit_by_user(EXPLORE_ASK_PER_USER))],
)
async def ask(
    body: ExploreAskIn, _: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> ExploreAskOut:
    return await ask_service.ask(db, body.question)


@router.post(
    "/industries",
    response_model=IndustryAskOut,
    dependencies=[Depends(limit_by_user(EXPLORE_INDUSTRY_ASK_PER_USER))],
)
async def ask_for_industry(
    body: IndustryAskIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> IndustryAskOut:
    """Any industry the person typed: ours now, or defined and built for them."""
    return await industry_requests.ask_sourcing(
        db, user_id=user_id, words=body.words, location=body.location
    )


@router.post(
    "/read-sentence",
    response_model=ReadSentenceOut,
    dependencies=[Depends(limit_by_user(EXPLORE_SENTENCE_PER_USER))],
)
async def read_sentence(
    body: ReadSentenceIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> ReadSentenceOut:
    """Read the opening sentence into editable parts, each our guess."""
    return await sentence_service.read(db, user_id=user_id, sentence=body.sentence)


@router.get("/searches", response_model=ExploreSearchList)
async def search_history(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> ExploreSearchList:
    """The industries this person searched for, newest first."""
    return await industry_requests.history(db, user_id=user_id)


@router.delete("/searches/{search_id}", status_code=204)
async def hide_search(
    search_id: UUID,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Removes one search from this person's history."""
    if not await industry_requests.hide_search(db, user_id=user_id, search_id=search_id):
        raise HTTPException(status_code=404, detail="Search not found")


@router.get("/{industry}/related", response_model=RelatedList)
async def related_industries(
    industry: str = Path(..., pattern=SLUG),
    _: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> RelatedList:
    """Industries close to this one: shared companies first, then shared words."""
    found = await related_service.related(db, industry)
    if found is None:
        raise HTTPException(status_code=404, detail="Industry not found")
    return found


@router.get("/{industry}/state", response_model=IndustryAskOut)
async def industry_state(
    industry: str = Path(..., pattern=SLUG),
    _: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> IndustryAskOut:
    """Whether an industry asked for is open yet; asked again while building."""
    return await industry_requests.state_sourcing(db, industry)


# Declared before /{industry}, which would otherwise take "feed" as a slug.
@router.get("/feed", response_model=FeedOut)
async def get_feed(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> FeedOut:
    return await feed_service.get_feed(db, user_id)


@router.get("/{industry}", response_model=IndustryOut)
async def get_industry(
    industry: str = Path(..., pattern=SLUG),
    companies_limit: int = Query(explore.COMPANY_PAGE, ge=1, le=explore.COMPANY_PAGE_MAX),
    companies_offset: int = Query(0, ge=0),
    _: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> IndustryOut:
    return await explore.get_industry(
        db, industry, companies_limit=companies_limit, companies_offset=companies_offset
    )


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


@router.get("/{industry}/changes", response_model=IndustryChangesOut)
async def get_changes(
    industry: str = Path(..., pattern=SLUG),
    _: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> IndustryChangesOut:
    """How this industry's headline counts moved across the versions we hold."""
    return await explore.get_changes(db, industry)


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
