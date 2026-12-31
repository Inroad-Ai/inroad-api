"""Two free-text answers into the rows the match is filled from. One model
call on the platform key; the person confirms the read-back before anything
reaches their profile."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.core.errors import AppError
from app.core.llm.base import BaseLLMProvider
from app.schemas.onboarding import (
    JourneyKey,
    UnderstandConfirm,
    UnderstandFields,
    UnderstandOut,
    UnderstandRow,
)
from app.schemas.profile import RegionOption, WorkPreferenceOption

_NOT_STATED = "Not stated"

# No counts here: how many a search finds is not known before it runs.
_MEANING: dict[str, str] = {
    "job_seeker": "We would look for companies and openings that fit your background.",
    "founder": "We would look for customers who could buy from you.",
    "explore": "We would show you every industry IntroLee covers and the companies in them.",
    "meet_people": "We would look for people worth an introduction.",
    "general": "We would look for the companies, people and facts it needs, and draft messages "
    "you approve.",
}

_UNREADABLE = AppError("unreadable", "We did not understand that.", status_code=422)

_PROMPT = (
    "A person described themselves and what they want next. Read it into fields.\n\n"
    "Rules:\n"
    "- Use only what the text says. Leave a field empty rather than guess, with "
    "two exceptions: seniority and suggested_journey may be your best reading.\n"
    "- seniority is one of: junior, mid, senior, lead, principal. Never anything else.\n"
    "- readable is false when the text says nothing about the person or their "
    "goal (gibberish, a single word with no meaning).\n"
    "- target_roles are job titles they want, not titles they hold.\n"
    "- work_preference only from: remote, hybrid, onsite, relocation. regions "
    "only when they would relocate, from: pakistan, middle_east, gulf_saudi, uae, "
    "europe, uk, us, canada, worldwide.\n"
    "- skills are individual technologies or disciplines.\n"
    "- Never record age, health, religion, family, nationality or any other "
    "personal trait; leave such details out entirely.\n"
    "- suggested_journey: job_seeker (wants a job), founder (building a "
    "company, wants customers), explore (curious about an industry), "
    "meet_people (wants introductions).\n\n"
    "About them:\n{about}\n\nWhat they want:\n{goal}"
)


class _Extraction(BaseModel):
    readable: bool
    name: str | None = None
    role: str | None = None
    years_experience: int | None = Field(default=None, ge=0, le=60)
    skills: list[str] = Field(default_factory=list, max_length=20)
    location: str | None = None
    looking_for: str | None = None
    not_looking_for: str | None = None
    timeline: str | None = None
    seniority: Literal["junior", "mid", "senior", "lead", "principal"] | None = None
    target_roles: list[str] = Field(default_factory=list, max_length=6)
    work_preference: list[Literal["remote", "hybrid", "onsite", "relocation"]] = Field(
        default_factory=list
    )
    regions: list[str] = Field(default_factory=list)
    suggested_journey: JourneyKey = "job_seeker"

    # json_object mode only describes the schema, so the model sends null for a
    # list it has nothing for, or one bare string; rejecting either fails onboarding.
    @field_validator("skills", "target_roles", "work_preference", "regions", mode="before")
    @classmethod
    def _as_list(cls, value: object) -> object:
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [value]
        return value


def _row(label: str, value: str | None, source: Literal["told", "inferred"] = "told"):
    return UnderstandRow(label=label, value=value or _NOT_STATED, source=source)


def _years(years: int | None) -> str | None:
    return None if years is None else f"{years} years"


def _about_rows(read: _Extraction) -> list[UnderstandRow]:
    # Years and skills describe a job search. A founder is asked about the product later.
    career = (
        []
        if read.suggested_journey == "founder"
        else [
            _row("Experience", _years(read.years_experience)),
            _row("Skills", ", ".join(read.skills)),
        ]
    )
    return [
        _row("Name", read.name),
        _row("Role", read.role),
        *career,
        _row("Location", read.location),
    ]


async def understand(*, about: str, goal: str, provider: BaseLLMProvider) -> UnderstandOut:
    read = await provider.generate_structured(
        _PROMPT.format(about=about.strip(), goal=goal.strip() or "(not written)"), _Extraction
    )
    if not read.readable:
        raise _UNREADABLE

    regions = [RegionOption(region) for region in read.regions if region in RegionOption]
    preference = [WorkPreferenceOption(value) for value in read.work_preference]
    roles = [role.strip() for role in read.target_roles if role.strip()]
    confirm = (
        UnderstandConfirm(
            label="Seniority",
            question=f"Seniority: we would aim for {read.seniority}. Right?",
            value=read.seniority,
        )
        if read.seniority and read.suggested_journey == "job_seeker"
        else None
    )
    return UnderstandOut(
        about=_about_rows(read),
        goal=[
            # Their own words when nothing was picked out, so the read-back is never empty.
            _row("Looking for", read.looking_for or ", ".join(roles) or goal.strip()[:200]),
            _row("Not looking for", read.not_looking_for),
            _row("Timeline", read.timeline),
        ],
        confirm=confirm,
        meaning=_MEANING[read.suggested_journey],
        suggested_journey=read.suggested_journey,
        fields=UnderstandFields(
            target_roles=roles,
            work_preference=preference,
            regions=regions,
            location=read.location,
            years_experience=read.years_experience,
            skills=read.skills,
        ),
    )
