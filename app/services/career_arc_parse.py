from __future__ import annotations

import logging
import time

from app.core.career_arc_errors import CareerArcNotFound
from app.core.llm.base import BaseLLMProvider
from app.schemas.career_arc import CareerArcParseResult
from app.services.career_arc_build import build_document, stories_of
from app.services.career_arc_checks import (
    find_unsupported_numbers,
    find_unsupported_role_numbers,
)
from app.services.career_arc_chunks import split_into_chunks
from app.services.career_arc_extract import Progress, extract_sections
from app.services.career_arc_merge import merge_extractions

logger = logging.getLogger(__name__)


async def parse_career_arc_text(
    text: str, *, provider: BaseLLMProvider, on_progress: Progress | None = None
) -> CareerArcParseResult:
    started = time.monotonic()
    chunks = split_into_chunks(text)
    if on_progress:
        await on_progress("extracting", 0, len(chunks))
    extractions, warnings = await extract_sections(
        chunks, provider=provider, on_progress=on_progress
    )

    merged = merge_extractions(extractions)
    if not merged.roles:
        raise CareerArcNotFound()
    if on_progress:
        await on_progress("checking", len(chunks), len(chunks))

    document, build_warnings = build_document(merged)
    warnings = [
        *warnings,
        *build_warnings,
        *find_unsupported_numbers(stories_of(document), text),
        *find_unsupported_role_numbers(document.roles, text),
    ]
    logger.info(
        "career arc parse: chars=%d sections=%d roles=%d stories=%d warnings=%d seconds=%.1f",
        len(text),
        len(chunks),
        len(document.roles),
        document.story_count,
        len(warnings),
        time.monotonic() - started,
    )
    return CareerArcParseResult(document=document, warnings=warnings)
