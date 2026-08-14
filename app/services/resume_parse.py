"""Resume bytes to a validated ResumeParseResult. Extraction is mechanical
and lives in utils; this is the orchestration around the model call."""

from __future__ import annotations

from app.core.llm.base import BaseLLMProvider
from app.schemas.resume import ResumeParseResult
from app.utils.resume_text import extract_text

_PROMPT = (
    "Extract the candidate's details from this resume.\n\n"
    "Rules:\n"
    "- Use only what the resume says. Do not infer, complete, or invent a "
    "value that is not written there.\n"
    "- Omit any field the resume does not give you.\n"
    "- Keep dates in the wording the resume uses.\n"
    "- skills is the individual technologies and disciplines listed, not "
    "whole sentences.\n\n"
    "Resume:\n{text}"
)


async def parse_resume(
    *, data: bytes, content_type: str, provider: BaseLLMProvider
) -> ResumeParseResult:
    """Raises the extraction errors from utils.resume_text, or LLMError if the
    model never returns output matching the schema. The file is never written
    anywhere: the text is extracted, used, and dropped with this call."""
    text = extract_text(data, content_type)
    return await provider.generate_structured(_PROMPT.format(text=text), ResumeParseResult)
