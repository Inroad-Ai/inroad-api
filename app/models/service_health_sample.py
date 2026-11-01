"""A compact, append-only observation made by the admin health poller."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ServiceHealthSample(Base):
    __tablename__ = "service_health_samples"
    __table_args__ = (
        CheckConstraint("status IN ('ok', 'degraded', 'down')", name="ck_service_health_status"),
        Index("ix_service_health_samples_service_checked", "service", "checked_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
    service: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    details: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, server_default="{}"
    )
