"""Our copy of each industry inroad-sourcing publishes (GET /v1/industries).
Public data only, no user id: Explore keeps working when sourcing is down,
and a page never mixes two versions, because a copy replaces one industry in
one transaction. Events are only ever added; a problem that is gone stays,
marked inactive, so a saved link still opens."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list

PROBLEM_KINDS = ("shared", "other", "unknown")
EVENT_KINDS = ("funding", "hiring", "launch", "other")
PRIMER_STATUSES = ("ready", "not_ready")


def _industry() -> ForeignKey:
    return ForeignKey("industries.slug", ondelete="CASCADE")


class Industry(Base):
    __tablename__ = "industries"

    slug: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    blurb: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    # [{slug, name}] and sourcing's counts block, as published.
    sub_industries: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    counts: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    people: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    communities: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    problems_shown_first: Mapped[int] = mapped_column(Integer, nullable=False)
    missing: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    notes: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    copied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class IndustryCompany(Base):
    __tablename__ = "industry_companies"

    industry_slug: Mapped[str] = mapped_column(Text, _industry(), primary_key=True)
    domain: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    sub_industry: Mapped[str | None] = mapped_column(Text, nullable=True)
    problem: Mapped[str | None] = mapped_column(Text, nullable=True)
    problem_slug: Mapped[str | None] = mapped_column(Text, nullable=True)
    approach: Mapped[str | None] = mapped_column(Text, nullable=True)
    one_line: Mapped[str | None] = mapped_column(Text, nullable=True)
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    quote_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    role_words: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    software_roles_90d: Mapped[int] = mapped_column(Integer, nullable=False)
    funding_rounds_12m: Mapped[int] = mapped_column(Integer, nullable=False)
    hiring_posts_90d: Mapped[int] = mapped_column(Integer, nullable=False)
    # Card facts from sourcing; each null when no source carried it.
    founded_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    team_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    country: Mapped[str | None] = mapped_column(Text, nullable=True)
    charge: Mapped[str | None] = mapped_column(Text, nullable=True)
    charge_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # {amount_usd, announced_on, stage, is_first} or null.
    latest_funding: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    __table_args__ = (
        Index("industry_companies_problem_idx", "industry_slug", "problem_slug"),
        Index("industry_companies_domain_idx", "domain"),
    )


class IndustryCountSnapshot(Base):
    """One row per published version: the headline counts as of that copy, so
    Explore can show how an industry's numbers moved over time. Append only,
    like the feed; a re-copy of the same version adds nothing."""

    __tablename__ = "industry_count_history"

    industry_slug: Mapped[str] = mapped_column(Text, _industry(), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    read_on: Mapped[date] = mapped_column(Date, nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    companies: Mapped[int] = mapped_column(Integer, nullable=False)
    funding_rounds_12m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hiring_posts_90d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    known_year: Mapped[int] = mapped_column(Integer, nullable=False)
    started_recent: Mapped[int] = mapped_column(Integer, nullable=False)


class IndustryProblem(Base):
    __tablename__ = "industry_problems"

    industry_slug: Mapped[str] = mapped_column(Text, _industry(), primary_key=True)
    slug: Mapped[str] = mapped_column(Text, primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    # [{slug, name, domains, software_roles_90d}]
    approaches: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    domains: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    software_roles_90d: Mapped[int] = mapped_column(Integer, nullable=False)
    software_fit: Mapped[str | None] = mapped_column(Text, nullable=True)
    # [{title, company_name, domain, url, seen_on}]: the postings behind software_fit.
    software_roles: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    # Order in the latest version (biggest shared first); null once inactive.
    position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # False once a newer version no longer has it: kept so saved links open.
    active: Mapped[bool] = mapped_column(nullable=False, default=True)

    __table_args__ = (
        CheckConstraint(in_list("kind", PROBLEM_KINDS), name="industry_problems_kind_check"),
    )


class IndustryEvent(Base):
    """The feed. Rows are only added: a new version adds its new events and
    never removes the old ones."""

    __tablename__ = "industry_events"

    industry_slug: Mapped[str] = mapped_column(Text, _industry(), primary_key=True)
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    domain: Mapped[str] = mapped_column(Text, nullable=False)
    company_name: Mapped[str] = mapped_column(Text, nullable=False)
    happened_on: Mapped[date] = mapped_column(Date, nullable=False)
    proof: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_name: Mapped[str] = mapped_column(Text, nullable=False)
    found_on: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(in_list("kind", EVENT_KINDS), name="industry_events_kind_check"),
        Index("industry_events_feed_idx", "industry_slug", "happened_on", "key"),
    )


class ExplorePrimer(Base):
    __tablename__ = "explore_primers"

    industry_slug: Mapped[str] = mapped_column(Text, _industry(), primary_key=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    audience: Mapped[str] = mapped_column(Text, nullable=False)
    written_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    sections: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    courses: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        CheckConstraint(in_list("status", PRIMER_STATUSES), name="explore_primers_status_check"),
    )
