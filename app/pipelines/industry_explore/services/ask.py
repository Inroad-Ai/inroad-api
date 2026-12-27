"""The Explore question box (LLD step 10): a question becomes a page that
really exists in our copy: an industry, maybe a problem, maybe a filter.
Word match only in this version; the one model call for questions with no
matching word is not built yet, so those answer "not covered yet" with the
industries we do have. The question is never stored."""

from __future__ import annotations

import re
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.pipelines.industry_explore.db import industries as industries_db
from app.pipelines.industry_explore.models.industry import Industry, IndustryProblem
from app.pipelines.industry_explore.schemas.explore import ExploreAskOut

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    {
        "a",
        "about",
        "an",
        "and",
        "any",
        "anybody",
        "anyone",
        "are",
        "at",
        "be",
        "but",
        "by",
        "companies",
        "company",
        "do",
        "does",
        "for",
        "from",
        "hire",
        "hiring",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "job",
        "jobs",
        "know",
        "me",
        "more",
        "my",
        "of",
        "on",
        "or",
        "our",
        "people",
        "so",
        "someone",
        "tech",
        "the",
        "their",
        "them",
        "there",
        "these",
        "they",
        "this",
        "to",
        "understand",
        "want",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "work",
        "working",
        "works",
    }
)
_FILTERS: tuple[tuple[Literal["hiring", "funding", "launches"], frozenset[str]], ...] = (
    ("hiring", frozenset({"hiring", "hire", "hires", "jobs", "job", "roles", "openings"})),
    ("funding", frozenset({"funding", "funded", "raised", "raise", "investors", "rounds"})),
    ("launches", frozenset({"launch", "launches", "launched", "product", "products"})),
)
_FILTER_PATH = {"hiring": "hiring", "funding": "funding", "launches": "launch"}


def words(text: str) -> set[str]:
    found = set()
    for word in _WORD.findall(text.lower()):
        if word in _STOP or len(word) < 2:
            continue
        found.add(word)
        # A plain plural: "costs" meets "cost". "batteries" stays itself.
        if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
            found.add(word[:-1])
    return found


def _filter(raw: str) -> Literal["hiring", "funding", "launches"] | None:
    every = set(_WORD.findall(raw.lower()))
    for name, triggers in _FILTERS:
        if every & triggers:
            return name
    return None


def _names(text: str, asked: set[str]) -> bool:
    """Every word of a name is in the question, so "AI video" never lands on
    "AI infrastructure" for sharing the word "AI"."""
    name = words(text)
    return bool(name) and name <= asked


def best_match(
    question: str, industries: list[Industry], problems: list[IndustryProblem]
) -> tuple[Industry | None, IndustryProblem | None]:
    asked = words(question)
    if not asked:
        return None, None
    best: tuple[int, Industry | None, IndustryProblem | None] = (0, None, None)
    by_slug = {i.slug: i for i in industries}
    for problem in problems:
        shared = asked & words(problem.title)
        if len(shared) < 2 and not _names(problem.title, asked):
            continue
        score = 2 * len(shared)
        if score > best[0] and problem.industry_slug in by_slug:
            best = (score, by_slug[problem.industry_slug], problem)
    for industry in industries:
        names = [industry.name, *(str(sub.get("name", "")) for sub in industry.sub_industries)]
        if not any(_names(n, asked) for n in names):
            continue
        score = max(len(asked & words(n)) for n in names)
        if score > best[0]:
            best = (score, industry, None)
    return best[1], best[2]


async def ask(db: AsyncSession, question: str) -> ExploreAskOut:
    industries = await industries_db.all_industries(db)
    problems = [p for i in industries for p in await industries_db.active_problems(db, i.slug)]
    industry, problem = best_match(question, industries, problems)
    if industry is None:
        return ExploreAskOut(status="not_covered", covered=[i.name for i in industries])
    flt = _filter(question)
    if problem is not None:
        href = f"/explore/{industry.slug}/{problem.slug}"
    elif flt is not None:
        href = f"/explore/{industry.slug}/moving?kind={_FILTER_PATH[flt]}"
    else:
        href = f"/explore/{industry.slug}"
    return ExploreAskOut(
        status="found",
        href=href,
        industry=industry.slug,
        problem=problem.slug if problem else None,
        filter=flt,
    )
