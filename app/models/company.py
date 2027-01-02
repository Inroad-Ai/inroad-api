from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list

STAGE_VALUES = (
    "researched",
    "contacted",
    "responded",
    "interviewing",
    "closed",
    "rejected",
)


# 1 for a job in another city than the person's own. Written out, not built with bound
# values: the query has to read exactly as companies_user_goal_fit_idx does to use it.
IN_OTHER_CITY = text(
    "(CASE WHEN (match_facts ->> 'other_city'::text) = 'true'::text THEN 1 ELSE 0 END)"
)


class Company(Base):
    __tablename__ = "companies"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("goals.id", ondelete="CASCADE"), nullable=False
    )
    domain: Mapped[str] = mapped_column(Text, nullable=False)
    homepage_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    homepage_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    homepage_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    logo_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_hiring: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Null means "could not determine", distinct from 0. Never coerce this.
    open_roles: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hiring_source: Mapped[str | None] = mapped_column(Text, nullable=True)
    careers_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    sample_roles: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'")
    )
    # Synthesized CompanyProfile fields (what they do, problem solved, intro,
    # tech stack, size, funding). Nothing here needs per-field querying yet,
    # same reasoning as profiles.resume_parsed_json.
    profile_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # Set only when this company came from a company-match run, not manual
    # domain research - null on every company researched by URL. This alone
    # is what distinguishes "you found this" from "the platform found this."
    matched_role_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    matched_role_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    matched_posted_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # How well the matched role fits the person (0 to 100) and why, how the
    # company was verified (ats_proof, domain_check) and where it was found.
    fit_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fit_reasons: Mapped[list[str] | None] = mapped_column(ARRAY(Text), nullable=True)
    verified_via: Mapped[str | None] = mapped_column(String(40), nullable=True)
    match_source: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # schemas.job_match.JobFacts: place, workplace, salary and the one gap.
    match_facts: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # Who the user has picked as the outreach target for this company. A
    # person's own stage tracks that individual's outreach progress; this is
    # a separate, explicit "this is the one" pointer, not inferred from it.
    primary_contact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("people.id", ondelete="SET NULL"), nullable=True
    )
    stage: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'researched'"))
    # First transition into 'contacted' only, not updated on later re-entries.
    # Overview's time-boxed "reached out" card queries this.
    contacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("companies_user_goal_idx", "user_id", "goal_id"),
        # The orders the lists are read in: newest, newest in a stage, best fit.
        Index(
            "companies_user_goal_updated_idx",
            "user_id",
            "goal_id",
            text("updated_at DESC"),
            "domain",
        ),
        Index(
            "companies_user_goal_stage_updated_idx",
            "user_id",
            "goal_id",
            "stage",
            text("updated_at DESC"),
        ),
        Index(
            "companies_user_goal_fit_idx",
            "user_id",
            "goal_id",
            IN_OTHER_CITY,
            text("fit_score DESC NULLS LAST"),
            "domain",
        ),
        UniqueConstraint("user_id", "goal_id", "domain", name="companies_user_goal_domain_key"),
        CheckConstraint(in_list("stage", STAGE_VALUES), name="companies_stage_check"),
        CheckConstraint(
            "fit_score IS NULL OR (fit_score >= 0 AND fit_score <= 100)",
            name="companies_fit_score_range",
        ),
        Index("companies_user_stage_idx", "user_id", "stage"),
        Index("companies_user_contacted_at_idx", "user_id", "contacted_at"),
        Index("companies_user_created_at_idx", "user_id", "created_at"),
    )
