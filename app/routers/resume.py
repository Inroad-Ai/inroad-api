"""Parses an uploaded resume and returns the result. Writes nothing: the user
reviews and edits the parse, and whatever they confirm is saved through
PUT /api/profile like any other profile change."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, UploadFile

from app.core.auth import require_user_id
from app.core.llm.base import BaseLLMProvider
from app.schemas.resume import ResumeParseResult
from app.services import resume_parse as resume_parse_service
from app.services.llm_resolver import require_llm_provider

router = APIRouter(prefix="/api/resume", tags=["resume"])

# Built once at import, not per request: the dependency itself does the
# per-user resolution; this just binds it to the resume_parse purpose.
_resume_provider = require_llm_provider("resume_parse")


@router.post("/parse", response_model=ResumeParseResult, dependencies=[Depends(require_user_id)])
async def parse_resume(
    file: UploadFile = File(...),
    provider: BaseLLMProvider = Depends(_resume_provider),
) -> ResumeParseResult:
    return await resume_parse_service.parse_resume(
        data=await file.read(),
        content_type=file.content_type or "",
        provider=provider,
    )
