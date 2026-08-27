"""What a resume parse returns. Everything except the list fields is
optional: a resume can genuinely omit any of it, and an absent field is not
a parse failure."""

from __future__ import annotations

from pydantic import BaseModel, Field


class WorkHistoryEntry(BaseModel):
    company: str | None = None
    title: str | None = None
    # Free text, not a date type. Resumes write "Mar 2021", "2021", "Summer
    # 2021"; coercing that to a date loses information and fails the parse
    # over formatting. Normalizing is a later concern, if anything needs it.
    start_date: str | None = None
    end_date: str | None = None
    description: str | None = None


class EducationEntry(BaseModel):
    institution: str | None = None
    degree: str | None = None
    field: str | None = None
    end_date: str | None = None


class ProjectEntry(BaseModel):
    name: str | None = None
    description: str | None = None
    # Side projects are usually the one part of a resume with something
    # linkable attached, and outreach has a use for it.
    url: str | None = None


class ResumeParseResult(BaseModel):
    full_name: str | None = None
    # str, not EmailStr: a typo in the resume should not fail the whole parse
    # and burn the provider's retries on something no retry will fix.
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    linkedin_url: str | None = None
    github_url: str | None = None
    portfolio_url: str | None = None
    # The resume's own summary or profile section, copied, not written. A
    # resume without one leaves this absent rather than getting one generated.
    summary: str | None = None
    skills: list[str] = Field(default_factory=list)
    work_history: list[WorkHistoryEntry] = Field(default_factory=list)
    education: list[EducationEntry] = Field(default_factory=list)
    projects: list[ProjectEntry] = Field(default_factory=list)
