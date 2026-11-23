from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from app.core.career_arc_errors import CareerArcAiUnavailable
from app.core.career_arc_limits import CHUNK_CONCURRENCY, MAX_CHUNK_SPLITS, MIN_SPLITTABLE_CHARS
from app.core.llm.base import BaseLLMProvider, LLMError, LLMIncompleteResponseError
from app.schemas.career_arc import CareerArcExtraction, ParseWarning
from app.services.career_arc_merge import merge_extractions

logger = logging.getLogger(__name__)

Progress = Callable[[str, int, int], Awaitable[None]]

_PROMPT = (
    "This is section {number} of {total} of a longer career document. Extract "
    "what THIS section contains.\n\n"
    "Rules:\n"
    "- roles: each job, project, open source contribution, period of study, "
    "organization, volunteering, or giving back this section describes. kind "
    "is job, project, open_source, education, organization, volunteering, "
    "giving, or other. giving is money or support the author gave to a person "
    "or cause. If this section carries on from a role named earlier and does "
    "not name it again, leave organization and role empty. Never guess a "
    "name.\n"
    "- Project details. status: live, shipped, in_progress, paused, or "
    "retired. ownership: solo, led, or contributed. team_size: a number. "
    "audience: who uses it, in words. links: repository, demo, write-ups.\n"
    "- Organization, volunteering and giving details. cause: why it exists, "
    "in a line. commitment: time or money, in words. reach: who it helped, in "
    "words or numbers. is_current: true only if the section says it is still "
    "going.\n"
    "- stories: inside a role, each distinct piece of work with its own "
    "what, why, how, and result. Documents often number them 'Story 1', "
    "'Story 2'. One story per piece of work.\n"
    "- Story fields. situation: what it was and the problem. my_role: what the "
    "author was responsible for. actions: how it was done, the steps in order. "
    "why: the business and technical reasons. trade_offs: options considered "
    "and what was given up. outcome: the result, with numbers as written. "
    "limits: how far the result can be trusted, the method and the caveats. "
    "lessons: mistakes and what the author would do differently.\n"
    "- Summarise code, SQL, diagrams, and tables in a sentence. Never copy "
    "them. Keep each field under about 120 words.\n"
    "- Use only what the section says. Never invent or estimate a number, "
    "date, employer, or outcome. Keep the author's own words and do not fix "
    "spelling.\n"
    "- Text that fits no field goes in the story's notes. Leave a field out "
    "rather than guess.\n"
    "- role.overview: what the company or product was. role.stack: tools used "
    "there.\n"
    "- themes: patterns the author says repeat across their work. principles: "
    "rules the author says they work by. skills: tools and technologies "
    "listed. story: the author's own summary of their career, only if this "
    "section is that summary. looking_for: what the author says they want "
    "next.\n"
    "- recognition: awards, rankings, certifications, talks, and articles, "
    "each with who gave it and the year. not_looking_for: what the author says "
    "they do not want. working_style: the author's own short answers on "
    "feedback, communication, decisions, what energizes them, and what drains "
    "them.\n"
    "- strengths: a soft skill the section clearly shows, such as mentoring or "
    "public speaking, with how_it_shows in the author's words and "
    "evidence_titles copied exactly from story titles in THIS section. Suggest "
    "only what a story shows. Never infer health, religion, politics, family, "
    "or immigration status. Record such a thing only if the section states it, "
    "and then only as a giving or other role.\n"
    "- Ignore formatting symbols, page numbers, and repeated headers or "
    "footers.\n\n"
    "Section:\n{text}"
)


async def extract_sections(
    chunks: list[str], *, provider: BaseLLMProvider, on_progress: Progress | None = None
) -> tuple[list[CareerArcExtraction], list[ParseWarning]]:
    """Reads the sections a few at a time. A section the model cannot read is
    reported and skipped; only when none can be read does the whole read fail."""
    gate = asyncio.Semaphore(CHUNK_CONCURRENCY)
    done = 0

    async def read(index: int, text: str) -> CareerArcExtraction | None:
        nonlocal done
        async with gate:
            try:
                return await _extract(provider, text, index + 1, len(chunks))
            except LLMError as exc:
                logger.warning("career arc section %d failed: %s", index + 1, exc.code)
                return None
            finally:
                done += 1
                if on_progress:
                    await on_progress("extracting", done, len(chunks))

    results = await asyncio.gather(*(read(index, text) for index, text in enumerate(chunks)))
    readable = [result for result in results if result is not None]
    if not readable:
        raise CareerArcAiUnavailable()
    failed = [
        ParseWarning(reason="section_failed", value=str(index + 1))
        for index, result in enumerate(results)
        if result is None
    ]
    return readable, failed


async def _extract(
    provider: BaseLLMProvider, text: str, number: int, total: int, depth: int = 0
) -> CareerArcExtraction:
    try:
        return await provider.generate_structured(
            _PROMPT.format(number=number, total=total, text=text), CareerArcExtraction
        )
    except LLMIncompleteResponseError:
        if depth >= MAX_CHUNK_SPLITS or len(text) < MIN_SPLITTABLE_CHARS:
            raise
        first, second = _halves(text)
        return merge_extractions(
            [
                await _extract(provider, first, number, total, depth + 1),
                await _extract(provider, second, number, total, depth + 1),
            ]
        )


def _halves(text: str) -> tuple[str, str]:
    middle = text.rfind("\n", 0, len(text) // 2 + 1)
    if middle <= 0:
        middle = len(text) // 2
    return text[:middle], text[middle:]
