from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

APPLY_URL_STATE_VALUES = ("verified", "board", "fallback", "unverified")


class Job(Base):
    """Shared pool, not scoped by user_id: this is public job-posting data
    surfaced by any user's research, deduped across everyone rather than
    owned by whoever researched it first."""

    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    domain: Mapped[str] = mapped_column(Text, nullable=False)
    company_name: Mapped[str] = mapped_column(Text, nullable=False)
    # The source's own posting id where it publishes one, otherwise a hash of
    # domain and title. Deduping on the title alone collapsed one role listed
    # in several countries into a single row.
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    source: Mapped[str | None] = mapped_column(Text, nullable=True)
    location: Mapped[str | None] = mapped_column(Text, nullable=True)
    remote: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    department: Mapped[str | None] = mapped_column(Text, nullable=True)
    employment_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    # When the source says the role was first published, which is not the
    # same as when we first saw it. Null for sources that publish no date.
    posted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Whether the apply url has been shown to resolve. See services/sources.
    apply_url_state: Mapped[str] = mapped_column(
        Text, nullable=False, server_default="unverified"
    )
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Set when the role stops appearing in its source's feed. Rows are kept
    # rather than deleted so a role that comes back can be recognised.
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint("domain", "external_id", name="jobs_domain_external_id_key"),
        CheckConstraint(
            "apply_url_state in ("
            + ", ".join(f"'{value}'" for value in APPLY_URL_STATE_VALUES)
            + ")",
            name="jobs_apply_url_state_check",
        ),
        Index("jobs_last_seen_at_idx", "last_seen_at"),
        Index(
            "jobs_open_posted_at_idx",
            "posted_at",
            postgresql_where=closed_at.is_(None),
        ),
    )
