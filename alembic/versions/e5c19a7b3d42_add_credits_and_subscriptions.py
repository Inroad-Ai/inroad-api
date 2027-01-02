"""add credit lots, credit charges and subscriptions

Revision ID: e5c19a7b3d42
Revises: d3b8f1e64a97
Create Date: 2027-01-01 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e5c19a7b3d42"
down_revision: str | Sequence[str] | None = "d3b8f1e64a97"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _user_id(**kwargs: bool) -> sa.Column:
    return sa.Column(
        "user_id",
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        **kwargs,
    )


def _id() -> sa.Column:
    return sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def upgrade() -> None:
    op.create_table(
        "credit_lots",
        _id(),
        _user_id(),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("order_id", sa.Text(), nullable=False, unique=True),
        sa.Column("granted", sa.Integer(), nullable=False),
        sa.Column("remaining", sa.Integer(), nullable=False),
        sa.Column("refunded", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _created_at(),
        sa.CheckConstraint("source IN ('pro', 'pack')", name="credit_lots_source_check"),
    )
    op.create_index("credit_lots_user_expires_idx", "credit_lots", ["user_id", "expires_at"])
    op.create_table(
        "credit_charges",
        _id(),
        _user_id(),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("ref", sa.Text(), nullable=False),
        sa.Column("free", sa.Boolean(), nullable=False),
        sa.Column("credits", sa.Integer(), nullable=False),
        sa.Column(
            "lots", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        _created_at(),
        sa.Column("returned_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "credit_charges_one_open_per_ref",
        "credit_charges",
        ["user_id", "ref"],
        unique=True,
        postgresql_where=sa.text("returned_at IS NULL"),
    )
    op.create_index("credit_charges_user_created_idx", "credit_charges", ["user_id", "created_at"])
    op.create_index(
        "credit_charges_open_created_idx",
        "credit_charges",
        ["created_at"],
        postgresql_where=sa.text("returned_at IS NULL"),
    )
    op.create_table(
        "subscriptions",
        _user_id(primary_key=True),
        sa.Column("polar_id", sa.Text(), nullable=False),
        sa.Column("polar_customer_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "cancel_at_period_end", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("event_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("subscriptions")
    op.drop_table("credit_charges")
    op.drop_table("credit_lots")
