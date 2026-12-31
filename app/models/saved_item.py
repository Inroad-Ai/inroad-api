from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, in_list

SAVED_KINDS = (
    "industry",
    "problem",
    "company",
    "product",
    "person",
    "opening",
    "primer",
    "community",
    "finding",
)
RELATIONS = ("saved", "followed")


class SavedItem(Base):
    """Something a person saved or followed, in their account so it is there
    on every device. It belongs to the person, not a goal: no goal change
    removes it. Following is silent: nobody is told."""

    __tablename__ = "saved_items"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    key: Mapped[str] = mapped_column(Text, nullable=False)
    relation: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    href: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        # One row per item and relation; saving again changes nothing.
        UniqueConstraint("user_id", "kind", "key", "relation", name="saved_items_user_item_key"),
        Index("saved_items_user_created_idx", "user_id", "created_at"),
        CheckConstraint(in_list("kind", SAVED_KINDS), name="saved_items_kind_check"),
        CheckConstraint(in_list("relation", RELATIONS), name="saved_items_relation_check"),
        # Only people and communities are followed.
        CheckConstraint(
            "relation = 'saved' or kind in ('person', 'community')",
            name="saved_items_follow_kind_check",
        ),
    )
