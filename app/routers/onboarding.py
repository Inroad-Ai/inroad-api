from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import require_user_id
from app.core.llm.base import BaseLLMProvider, LLMError
from app.core.llm.provider import get_llm_provider, get_resume_parse_llm_provider
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import (
    ONBOARDING_COMPLETE_PER_USER,
    ONBOARDING_LINK_PER_USER,
    ONBOARDING_LOOKUP_RETRY_PER_USER,
    ONBOARDING_SUGGEST_PER_USER,
    ONBOARDING_UNDERSTAND_PER_USER,
)
from app.db.session import get_db
from app.schemas.onboarding import (
    IntakeTurnIn,
    IntakeTurnOut,
    LinkReadIn,
    LinkReadOut,
    OnboardingCompleteIn,
    OnboardingCompleteOut,
    OnboardingDraftIn,
    OnboardingDraftOut,
    SuggestIn,
    SuggestOut,
    UnderstandIn,
    UnderstandOut,
)
from app.services.onboarding import complete, drafts, intake, link, suggest, understand
from app.utils.http_client import get_client, get_public_web_client

router = APIRouter(prefix="/api/onboarding", tags=["onboarding"])


def get_understand_provider() -> BaseLLMProvider:
    return get_llm_provider()


def get_suggest_provider() -> BaseLLMProvider | None:
    """The understand model. None when none is set up, so the screen keeps its own."""
    try:
        return get_understand_provider()
    except LLMError:
        return None


def get_link_site_provider() -> BaseLLMProvider | None:
    """None when no model is set up, so a pasted link still gives what needs none."""
    try:
        return get_llm_provider()
    except LLMError:
        return None


def get_link_resume_provider() -> BaseLLMProvider | None:
    """Always the platform key, as for an uploaded resume. None skips the resume."""
    try:
        return get_resume_parse_llm_provider()
    except LLMError:
        return None


@router.get("/draft", response_model=OnboardingDraftOut | None)
async def get_draft(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> OnboardingDraftOut | None:
    return await drafts.get_draft(db, user_id=user_id)


@router.put("/draft", response_model=OnboardingDraftOut)
async def put_draft(
    body: OnboardingDraftIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> OnboardingDraftOut:
    return await drafts.save_draft(db, user_id=user_id, body=body)


@router.delete("/draft", status_code=status.HTTP_204_NO_CONTENT)
async def delete_draft(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> Response:
    await drafts.discard(db, user_id=user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/complete",
    response_model=OnboardingCompleteOut,
    dependencies=[Depends(limit_by_user(ONBOARDING_COMPLETE_PER_USER))],
)
async def complete_onboarding(
    body: OnboardingCompleteIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> OnboardingCompleteOut:
    return await complete.complete(db, user_id=user_id, body=body)


@router.post(
    "/lookup/retry",
    response_model=OnboardingDraftOut,
    dependencies=[Depends(limit_by_user(ONBOARDING_LOOKUP_RETRY_PER_USER))],
)
async def retry_lookup(
    user_id: UUID = Depends(require_user_id), db: AsyncSession = Depends(get_db)
) -> OnboardingDraftOut:
    return await drafts.retry_lookup(db, user_id=user_id)


@router.post(
    "/understand",
    response_model=UnderstandOut,
    dependencies=[Depends(limit_by_user(ONBOARDING_UNDERSTAND_PER_USER))],
)
async def understand_text(
    body: UnderstandIn,
    user_id: UUID = Depends(require_user_id),
    provider: BaseLLMProvider = Depends(get_understand_provider),
) -> UnderstandOut:
    return await understand.understand(about=body.about, goal=body.goal, provider=provider)


@router.post(
    "/suggest",
    response_model=SuggestOut,
    dependencies=[Depends(limit_by_user(ONBOARDING_SUGGEST_PER_USER))],
)
async def suggest_answers(
    body: SuggestIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
    provider: BaseLLMProvider | None = Depends(get_suggest_provider),
) -> SuggestOut:
    """Up to 4 answers to offer under a question. Never an error: an empty list instead."""
    return await suggest.suggest(db, user_id=user_id, body=body, provider=provider)


@router.post(
    "/lookup/link",
    response_model=LinkReadOut,
    dependencies=[Depends(limit_by_user(ONBOARDING_LINK_PER_USER))],
)
async def read_link(
    body: LinkReadIn,
    user_id: UUID = Depends(require_user_id),
    site_provider: BaseLLMProvider | None = Depends(get_link_site_provider),
    resume_provider: BaseLLMProvider | None = Depends(get_link_resume_provider),
) -> LinkReadOut:
    return await link.read_link(
        body.url,
        github_http=get_client(),
        web_http=get_public_web_client(),
        site_provider=site_provider,
        resume_provider=resume_provider,
    )


@router.post("/intake/turn", response_model=IntakeTurnOut)
async def intake_turn(
    body: IntakeTurnIn,
    user_id: UUID = Depends(require_user_id),
    db: AsyncSession = Depends(get_db),
) -> IntakeTurnOut:
    """One answer in the first-screen conversation. Its own limits and any failure answer
    `fallback: true`, never an error, so onboarding is never blocked by it."""
    return await intake.turn(db, user_id=user_id, body=body)
