from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

# The request-scoped per-user LLM calls a user may redirect to their own key.
# A fixed set, enforced by a CHECK: adding one is a code change here plus a
# migration, not a silent widening. Resume parsing is not one of them: it
# always runs on the platform key (settings.resume_parse_llm_provider).
PURPOSE_VALUES = (
    "outreach_draft",
    "agent_concierge",
    "agent_planner",
    "agent_writer",
    "agent_reader",
)


def _in_list(column: str, values: tuple[str, ...]) -> str:
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} in ({joined})"


class LLMAssignment(Base):
    """One row per (user, purpose): which provider and model this user wants
    that feature to use. Absent means the platform default. `provider` has no
    CHECK, same reasoning as connections.provider - the provider list grows
    and is validated at the schema layer (see schemas/llm.py)."""

    __tablename__ = "llm_assignments"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "purpose", name="llm_assignments_user_purpose_key"),
        CheckConstraint(_in_list("purpose", PURPOSE_VALUES), name="llm_assignments_purpose_check"),
    )
