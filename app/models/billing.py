from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list

LOT_SOURCES = ("pro", "pack")


class CreditLot(Base):
    """Credits from one paid Polar order. Each lot runs out on its own date."""

    __tablename__ = "credit_lots"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    # Polar sends an order more than once: unique, so it is only ever added once.
    order_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    granted: Mapped[int] = mapped_column(Integer, nullable=False)
    # Below zero when an order is refunded after its credits were used.
    remaining: Mapped[int] = mapped_column(Integer, nullable=False)
    refunded: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(in_list("source", LOT_SOURCES), name="credit_lots_source_check"),
        Index("credit_lots_user_expires_idx", "user_id", "expires_at"),
    )


class CreditCharge(Base):
    """One paid action: a free use this month, or credits taken from lots."""

    __tablename__ = "credit_charges"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    action: Mapped[str] = mapped_column(Text, nullable=False)
    # What was paid for: a pipeline run id, or a research job id.
    ref: Mapped[str] = mapped_column(Text, nullable=False)
    free: Mapped[bool] = mapped_column(Boolean, nullable=False)
    credits: Mapped[int] = mapped_column(Integer, nullable=False)
    # Credits taken per lot id, so a failed run gives them back where they came from.
    lots: Mapped[dict[str, int]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "credit_charges_one_open_per_ref",
            "user_id",
            "ref",
            unique=True,
            postgresql_where=text("returned_at IS NULL"),
        ),
        Index("credit_charges_user_created_idx", "user_id", "created_at"),
        Index(
            "credit_charges_open_created_idx",
            "created_at",
            postgresql_where=text("returned_at IS NULL"),
        ),
    )


class Subscription(Base):
    """A person's Pro subscription, as Polar last described it."""

    __tablename__ = "subscriptions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    polar_id: Mapped[str] = mapped_column(Text, nullable=False)
    polar_customer_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    current_period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancel_at_period_end: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    # When Polar sent this state: an older event arriving late is ignored.
    event_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
