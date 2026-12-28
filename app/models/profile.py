from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Float, ForeignKey, String, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY, ENUM, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.home_place import HomePlace

WORK_PREFERENCE_VALUES = ("remote", "hybrid", "onsite", "relocation")
# Click-only relocation regions (onboarding); services/match_fit maps each to
# countries. The migration's CHECK lists the same values.
REGION_VALUES = (
    "pakistan",
    "middle_east",
    "gulf_saudi",
    "uae",
    "europe",
    "uk",
    "us",
    "canada",
    "worldwide",
)

# Regions a person can leave out (with any ISO country code) in
# excluded_places; services/match_fit maps each to countries.
EXCLUDED_REGION_VALUES = (
    "europe",
    "middle_east",
    "africa",
    "asia_pacific",
    "latin_america",
    "north_america",
)

# Reused by the migration so the type name can't drift between the two.
work_preference_option = ENUM(
    *WORK_PREFERENCE_VALUES, name="work_preference_option", create_type=False
)


class Profile(Base):
    __tablename__ = "profiles"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    first_name: Mapped[str] = mapped_column(Text, nullable=False)
    last_name: Mapped[str] = mapped_column(Text, nullable=False)
    email: Mapped[str] = mapped_column(Text, nullable=False)
    phone: Mapped[str | None] = mapped_column(Text, nullable=True)
    headline: Mapped[str | None] = mapped_column(Text, nullable=True)
    company: Mapped[str | None] = mapped_column(Text, nullable=True)
    photo_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    location: Mapped[str | None] = mapped_column(HomePlace, nullable=True)
    linkedin_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    github_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    portfolio_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    x_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The uploaded files are parsed in process and discarded; only these
    # validated structures are persisted. See inroad-docs docs/policies/data-handling.md.
    resume_parsed_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    career_arc_parsed_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # Years of experience the person typed in answer to a readiness question.
    # Read only when no dated job gives the years (match_fit.experience_years).
    stated_years: Mapped[float | None] = mapped_column(Float, nullable=True)
    stated_years_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # A key of services/career_fields.py the person picked; None
    # means the field is detected from their job titles each time.
    career_field: Mapped[str | None] = mapped_column(Text, nullable=True)
    specialties: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'")
    )
    shifts: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'")
    )
    work_preference: Mapped[list[str]] = mapped_column(
        ARRAY(work_preference_option), nullable=False, server_default=text("'{}'")
    )
    target_roles: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'")
    )
    regions: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'")
    )
    # Countries (ISO codes) and EXCLUDED_REGION_VALUES whose roles are never shown.
    excluded_places: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
