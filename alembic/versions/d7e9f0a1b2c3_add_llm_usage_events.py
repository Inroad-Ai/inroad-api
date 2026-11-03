"""add durable LLM usage accounting events

Revision ID: d7e9f0a1b2c3
Revises: c6d8e0f1a2b3
"""

import sqlalchemy as sa

from alembic import op

revision = "d7e9f0a1b2c3"
down_revision = "c6d8e0f1a2b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "llm_usage_events",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("purpose", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=256), nullable=False),
        sa.Column("key_source", sa.String(length=16), nullable=False),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("latency_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("outcome", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint("key_source IN ('platform', 'user')", name="llm_usage_events_key_source_check"),
        sa.CheckConstraint("input_tokens >= 0", name="llm_usage_events_input_tokens_check"),
        sa.CheckConstraint("output_tokens >= 0", name="llm_usage_events_output_tokens_check"),
        sa.CheckConstraint("latency_ms >= 0", name="llm_usage_events_latency_ms_check"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_llm_usage_events_user_created", "llm_usage_events", ["user_id", "created_at"])
    op.create_index("ix_llm_usage_events_created", "llm_usage_events", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_llm_usage_events_created", table_name="llm_usage_events")
    op.drop_index("ix_llm_usage_events_user_created", table_name="llm_usage_events")
    op.drop_table("llm_usage_events")
