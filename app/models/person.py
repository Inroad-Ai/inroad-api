from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

ROLE_VALUES = (
    "founder",
    "co_founder",
    "executive",
    "hr",
    "recruiter",
    "employee",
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
    company_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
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
    # First transition into 'contacted' only, same rule as companies.contacted_at.
    contacted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("people_user_goal_idx", "user_id", "goal_id"),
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
    )
