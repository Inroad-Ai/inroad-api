"""LLM structured-output shapes for the company-match pipeline."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class SearchQueries(BaseModel):
    """Output of build_search_queries: grounded in the candidate's actual
    profile, not a bare role name."""

    queries: list[str] = Field(default_factory=list)


class ExtractedPosting(BaseModel):
    """One job posting pulled out of raw Olostep search hits."""

    company_name: str
    role_title: Optional[str] = None
    posted_text: Optional[str] = None
    source_url: Optional[str] = None


class ExtractedPostings(BaseModel):
    postings: list[ExtractedPosting] = Field(default_factory=list)
