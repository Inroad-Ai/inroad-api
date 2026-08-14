"""What a resume parse returns. Everything except the list fields is
optional: a resume can genuinely omit any of it, and an absent field is not
a parse failure."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class WorkHistoryEntry(BaseModel):
    company: Optional[str] = None
    title: Optional[str] = None
    # Free text, not a date type. Resumes write "Mar 2021", "2021", "Summer
    # 2021"; coercing that to a date loses information and fails the parse
    # over formatting. Normalizing is a later concern, if anything needs it.
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    description: Optional[str] = None


class EducationEntry(BaseModel):
    institution: Optional[str] = None
    degree: Optional[str] = None
    field: Optional[str] = None
    end_date: Optional[str] = None


class ProjectEntry(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    # Side projects are usually the one part of a resume with something
    # linkable attached, and outreach has a use for it.
    url: Optional[str] = None


class ResumeParseResult(BaseModel):
    full_name: Optional[str] = None
    # str, not EmailStr: a typo in the resume should not fail the whole parse
    # and burn the provider's retries on something no retry will fix.
    email: Optional[str] = None
    phone: Optional[str] = None
    location: Optional[str] = None
    linkedin_url: Optional[str] = None
    github_url: Optional[str] = None
    portfolio_url: Optional[str] = None
    # The resume's own summary or profile section, copied, not written. A
    # resume without one leaves this absent rather than getting one generated.
    summary: Optional[str] = None
    skills: list[str] = Field(default_factory=list)
    work_history: list[WorkHistoryEntry] = Field(default_factory=list)
    education: list[EducationEntry] = Field(default_factory=list)
    projects: list[ProjectEntry] = Field(default_factory=list)
