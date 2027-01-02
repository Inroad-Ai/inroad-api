from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

ROLE_VALUES = (
    "founder",
    "co_founder",
    "executive",
    "hr",
    "recruiter",
    "employee",
    # A meet people person: no company role.
    "other",
)

STAGE_VALUES = (
    "found",
    "contacted",
    "replied",
    "closed",
)


OUTCOME_VALUES = (
    "bounced",
    "wrong_person",
    "no_reply",
)


def _in_list(column: str, values: tuple[str, ...]) -> str:
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} in ({joined})"


class Person(Base):
    """A named person found at a company - founder, exec, HR, recruiter,
    employee. Owns its own pipeline stage, independent of the company's
    research runs, which is why this is a table and not a JSON column on
    companies (unlike sample_roles, which has no lifecycle of its own).
    """

    __tablename__ = "people"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    goal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("goals.id", ondelete="CASCADE"), nullable=False
    )
    # Null for a meet people person an event or article names: no company row.
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), nullable=True
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    role_category: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    email: Mapped[str | None] = mapped_column(Text, nullable=True)
    linkedin_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Trust in `email` (services/email_trust.py) and where it came from; the
    # four move together with the email they describe.
    email_status: Mapped[str | None] = mapped_column(Text, nullable=True)
    email_confidence: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    email_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    email_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    first_found_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The page that lists the person.
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # What the user found out reaching this person (services/person_outcomes.py).
    outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # sha1(company_id:name.lower())[:16] - what a re-research upserts onto,
    # so finding the same person again updates this row instead of
    # duplicating it. Computed by the persistence layer, not by the model.
    dedup_key: Mapped[str] = mapped_column(Text, nullable=False)
    # Who to contact about the role, 1 first (services/contact_picker.py); null otherwise.
    contact_rank: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    contact_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A way in, not the person deciding on the hire (contact_picker's fallback).
    contact_fallback: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    stage: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'found'"))
    # Meet people (pipelines/meet_people/): the organization as the page names
    # it, the person's links, which sources found them, and the fit.
    org_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    org_domain: Mapped[str | None] = mapped_column(Text, nullable=True)
    headline: Mapped[str | None] = mapped_column(Text, nullable=True)
    location: Mapped[str | None] = mapped_column(Text, nullable=True)
    # What the organization does, one of describe.INDUSTRIES, and when it was read.
    industry: Mapped[str | None] = mapped_column(Text, nullable=True)
    described_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    links: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    found_by: Mapped[list[str] | None] = mapped_column(ARRAY(Text), nullable=True)
    fit_score: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    why: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The checks behind fit_score: [{criterion, result, evidence, points}].
    fit_breakdown: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Meet people: what the user and this person share, the page words saying
    # they are happy to be contacted, and the order after the user's weights.
    common_ground: Mapped[list | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    open_to_talk: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    rank_score: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pipeline_runs.id", ondelete="SET NULL"), nullable=True
    )
    # First transition into 'contacted' only, same rule as companies.contacted_at.
    contacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # When they were marked as having answered; cleared if they are moved back.
    replied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Meet people: while set, nobody writes to them.
    not_now_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    not_now_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("people_user_goal_idx", "user_id", "goal_id"),
        # The orders the lists are read in: newest, and newest in a stage.
        Index("people_user_goal_updated_idx", "user_id", "goal_id", text("updated_at DESC")),
        Index(
            "people_user_goal_stage_updated_idx",
            "user_id",
            "goal_id",
            "stage",
            text("updated_at DESC"),
        ),
        UniqueConstraint("company_id", "dedup_key", name="people_company_dedup_key_key"),
        CheckConstraint(_in_list("role_category", ROLE_VALUES), name="people_role_category_check"),
        CheckConstraint(_in_list("stage", STAGE_VALUES), name="people_stage_check"),
        CheckConstraint(
            "contact_rank is null or contact_rank between 1 and 3",
            name="people_contact_rank_check",
        ),
        CheckConstraint(
            f"outcome is null or {_in_list('outcome', OUTCOME_VALUES)}", name="people_outcome_check"
        ),
        Index("people_user_company_idx", "user_id", "company_id"),
        # sha1(goal_id:name:org)[:16] for people without a company.
        Index(
            "people_goal_dedup_no_company_key",
            "goal_id",
            "dedup_key",
            unique=True,
            postgresql_where=text("company_id IS NULL"),
        ),
    )
