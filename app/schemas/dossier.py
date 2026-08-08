"""Response shapes.

Every per-tool result is optional at the dossier level: a tool that failed or
timed out shows up as null plus an entry in `errors`, never as an exception.
"""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


class HomepageResult(BaseModel):
    url: str = Field(description="URL we requested")
    final_url: str = Field(description="URL after redirects")
    status_code: int
    title: Optional[str] = None
    description: Optional[str] = None
    headings: list[str] = Field(default_factory=list)
    word_count: int = 0


class NewsItem(BaseModel):
    title: str
    link: Optional[str] = None
    source: Optional[str] = None
    published: Optional[str] = None


class NewsResult(BaseModel):
    query: str
    count: int = 0
    items: list[NewsItem] = Field(default_factory=list)


class HiringResult(BaseModel):
    is_hiring: bool = False
    # None means "we could not count", which is different from 0 ("counted, none open").
    open_roles: Optional[int] = None
    source: Optional[str] = Field(
        default=None, description="greenhouse | lever | careers-page"
    )
    careers_url: Optional[str] = None
    sample_roles: list[str] = Field(default_factory=list)


class CompanyDossier(BaseModel):
    domain: str
    homepage: Optional[HomepageResult] = None
    news: Optional[NewsResult] = None
    hiring: Optional[HiringResult] = None
    errors: dict[str, str] = Field(
        default_factory=dict,
        description="tool name -> reason, present only for tools that failed",
    )
    partial: bool = Field(
        default=False, description="True when at least one tool failed or timed out"
    )
    from_cache: bool = Field(
        default=False,
        description="True when served from the TTL cache without any outbound HTTP",
    )
    elapsed_ms: int = 0
