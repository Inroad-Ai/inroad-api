from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, Integer, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class EnrichmentUsage(Base):
    """Provider lookups a user has spent in one calendar month (the first day
    of it), against the monthly cap. One row per user and month."""

    __tablename__ = "enrichment_usage"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    lookups: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
