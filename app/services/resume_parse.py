"""Resume bytes to a validated ResumeParseResult. Extraction is mechanical
and lives in utils; this is the orchestration around the model call."""

from __future__ import annotations

from app.core.llm.base import BaseLLMProvider, LLMInvalidResponseError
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
    "whole sentences.\n"
    "- summary is the resume's own summary, profile, or objective section, "
    "copied as written. If the resume has no such section, omit it. Do not "
    "write one from the rest of the resume.\n"
    "- projects is personal, academic, or side projects the resume lists "
    "under their own heading. Work done for an employer belongs in "
    "work_history, not here. For each project, url is its repository or "
    "source link, live_url is the deployed product link, and company is "
    "present only when the project was built for a named organization.\n"
    "- certificates is certifications, credentials, awards, and achievements.\n"
    "- languages is spoken or written languages. Map proficiency to exactly "
    "beginner, intermediate, professional, fluent, or native.\n\n"
    "Resume:\n{text}"
)

# Below this, a resume is too sparse for an empty extraction to be evidence of
# anything. Above it, extracting nothing at all means the model failed, not
# that the resume said nothing.
_MIN_TEXT_FOR_EMPTINESS_CHECK = 200


async def parse_resume(
    *, data: bytes, content_type: str, provider: BaseLLMProvider
) -> ResumeParseResult:
    """Raises the extraction errors from utils.resume_text, or an LLMError if
    the model fails, truncates, or returns an unusable extraction. The file is
    never written anywhere: the text is extracted, used, and dropped with this
    call."""
    text = extract_text(data, content_type)
    result = await provider.generate_structured(_PROMPT.format(text=text), ResumeParseResult)
    _reject_empty_extraction(result, text)
    return result


def _reject_empty_extraction(result: ResumeParseResult, text: str) -> None:
    """The one completeness rule that holds for every resume. Section-level
    rules do not: a resume can legitimately omit education, work history, or
    anything else, and failing those parses would be worse than the bug this
    guards against."""
    if len(text.strip()) < _MIN_TEXT_FOR_EMPTINESS_CHECK:
        return
    if result.model_dump(exclude_defaults=True):
        return
    raise LLMInvalidResponseError(
        "Model extracted nothing from a resume that has text in it",
        details={"resume_text_length": len(text.strip())},
    )
