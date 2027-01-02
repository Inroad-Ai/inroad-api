"""Parses an uploaded resume and returns the result. Writes nothing: the user
reviews and edits the parse, and whatever they confirm is saved through
PUT /api/profile like any other profile change."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, File, UploadFile

from app.core.analytics import Event, capture
from app.core.auth import require_user_id
from app.core.llm.base import BaseLLMProvider
from app.core.llm.provider import get_resume_parse_llm_provider
from app.core.rate_limit import limit_by_user
from app.core.rate_limit_policies import RESUME_PARSE_PER_USER
from app.schemas.resume import ResumeParseResult
from app.services import resume_parse as resume_parse_service
from app.utils.resume_text import MAX_RESUME_BYTES

router = APIRouter(prefix="/api/resume", tags=["resume"])


@router.post(
    "/parse",
    response_model=ResumeParseResult,
    dependencies=[Depends(limit_by_user(RESUME_PARSE_PER_USER))],
)
async def parse_resume(
    file: UploadFile = File(...),
    user_id: UUID = Depends(require_user_id),
    # Always the platform key: resume parsing is never routed to a user's own key.
    provider: BaseLLMProvider = Depends(get_resume_parse_llm_provider),
) -> ResumeParseResult:
    parsed = await resume_parse_service.parse_resume(
        data=await file.read(MAX_RESUME_BYTES + 1),
        content_type=file.content_type or "",
        provider=provider,
    )
    capture(Event.resume_uploaded, user_id=user_id)
    return parsed
