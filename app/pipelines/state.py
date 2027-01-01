"""Typed state for the company-match graph. Holds a live db session and LLM
provider directly, not just ids - LangGraph checkpointing isn't configured
here (nothing needs to resume a graph mid-flight yet), so nothing about
this state needs to be JSON-serializable, just typed and validated at each
node's own boundary."""

from __future__ import annotations

import operator
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm.base import BaseLLMProvider
from app.schemas.job_match import JobFacts, Widen


class ProfileSnapshot(BaseModel):
    """The profile fields the match query needs, trimmed from the full
    Profile row so nodes work with a plain typed value, not the ORM row."""

    target_roles: list[str] = Field(default_factory=list)
    work_preference: list[str] = Field(default_factory=list)
    regions: list[str] = Field(default_factory=list)
    excluded_places: list[str] = Field(default_factory=list)
    location: str | None = None
    skills: list[str] = Field(default_factory=list)
    work_history: list[dict[str, Any]] = Field(default_factory=list)
    projects: list[dict[str, Any]] = Field(default_factory=list)
    education: list[dict[str, Any]] = Field(default_factory=list)
    summary: str | None = None
    # Years the person typed; used only when no dated job gives them.
    stated_years: float | None = None
    stated_years_at: datetime | None = None
    # The field the person picked; None means detect it from job titles.
    career_field: str | None = None
    specialties: list[str] = Field(default_factory=list)
    shifts: list[str] = Field(default_factory=list)


class MatchCandidate(BaseModel):
    domain: str
    company_name: str | None = None
    matched_role_title: str | None = None
    matched_role_url: str | None = None
    matched_posted_text: str | None = None
    # Why the posting fits the person (location rule), from match_fit.
    fit_reason: str | None = None
    fit_score: int | None = None
    fit_reasons: list[str] = Field(default_factory=list)
    verified_via: str | None = None
    match_source: str | None = None
    facts: JobFacts = Field(default_factory=JobFacts)


class CompanyMatchState(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    db: AsyncSession
    # None when neither discovery nor research needs a model call here (the
    # sourcing backends).
    provider: BaseLLMProvider | None
    pipeline_run_id: UUID
    user_id: UUID
    goal_id: UUID
    profile: ProfileSnapshot
    # Loosened for this run only, because the person pressed it on the page.
    widen: list[Widen] = Field(default_factory=list)

    search_queries: list[str] = Field(default_factory=list)
    candidates: list[MatchCandidate] = Field(default_factory=list)
    # Next-best postings that also fit, used when a researched company fails.
    spare_candidates: list[MatchCandidate] = Field(default_factory=list)
    saved_company_ids: list[UUID] = Field(default_factory=list)
    # operator.add: parallel research_candidate branches (one per saved
    # company, fanned out via Send) each append their own result here rather
    # than overwriting the shared list - that's what makes the fan-out safe.
    researched_company_ids: Annotated[list[UUID], operator.add] = Field(default_factory=list)
    # {domain, elapsed_ms, stage_ms, research_reused, provider_usage} per
    # researched company, kept in each research step's output.
    research_reports: Annotated[list[dict[str, Any]], operator.add] = Field(default_factory=list)
    # utils.timing entries: {stage, ms, ...}. Kept in each step's output.
    timings: Annotated[list[dict[str, Any]], operator.add] = Field(default_factory=list)
    # Candidates dropped, by "sourcing.<reason>" (Stage A) and "fit.<reason>"
    # (Stage B). Kept in the discover step's output.
    rejected: dict[str, int] = Field(default_factory=dict)
    # What the person can change when nothing fit. Kept in the discover step's output.
    suggestions: list[str] = Field(default_factory=list)
    # The same, each with the profile action that does it. Kept in the discover step's output.
    nudges: list[dict[str, str]] = Field(default_factory=list)
    # Wider searches the page can offer next. Kept in the discover step's output.
    widen_options: list[dict[str, Any]] = Field(default_factory=list)
    # What sourcing said went wrong with the search ("2 of 4 searches failed").
    # Kept in the discover step's output.
    search_warnings: list[str] = Field(default_factory=list)


class ResearchCandidateInput(BaseModel):
    """What research_candidate actually receives: LangGraph delivers a Send
    fan-out's payload as a plain dict, not validated against a schema, so
    this is validated explicitly at the top of that node, same as any other
    external input at a boundary."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    db: AsyncSession
    provider: BaseLLMProvider | None
    pipeline_run_id: UUID
    user_id: UUID
    goal_id: UUID
    company_id: UUID
    candidate: MatchCandidate
    pool: Any = None
    # The failed match this one took the place of, kept in the step output.
    replaces: UUID | None = None
