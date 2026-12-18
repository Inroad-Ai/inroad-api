"""founder_products: a founder goal holds many products

Revision ID: a3c8e1f2b4d6
Revises: 9c4e2a7b1f53
Create Date: 2026-12-18 12:00:00.000000

Each founder goal's product moves from goals.intent into its own row, and the
goal's searches and site reads are tagged with that product in
pipeline_runs.subject, which is already part of the one-active-run key.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a3c8e1f2b4d6"
down_revision: Union[str, Sequence[str], None] = "9c4e2a7b1f53"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_FOUNDER_KINDS = "('founder_customers', 'founder_product_read')"


def upgrade() -> None:
    op.create_table(
        "founder_products",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("goal_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "intent",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("brief_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["goal_id"], ["goals.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "founder_products_user_goal_idx",
        "founder_products",
        ["user_id", "goal_id", "created_at"],
    )
    op.execute(
        "INSERT INTO founder_products (user_id, goal_id, intent, created_at) "
        "SELECT user_id, id, intent, created_at FROM goals "
        "WHERE journey = 'founder' AND intent <> '{}'::jsonb"
    )
    op.execute(
        "UPDATE pipeline_runs r SET subject = p.id::text FROM founder_products p "
        f"WHERE r.goal_id = p.goal_id AND r.user_id = p.user_id AND r.kind IN {_FOUNDER_KINDS} "
        "AND r.subject = ''"
    )
    op.execute("UPDATE goals SET intent = '{}'::jsonb WHERE journey = 'founder'")


def downgrade() -> None:
    op.execute(
        "UPDATE goals g SET intent = p.intent FROM ("
        "  SELECT DISTINCT ON (goal_id) goal_id, intent FROM founder_products"
        "  ORDER BY goal_id, created_at"
        ") p WHERE g.id = p.goal_id"
    )
    op.execute(f"UPDATE pipeline_runs SET subject = '' WHERE kind IN {_FOUNDER_KINDS}")
    op.drop_index("founder_products_user_goal_idx", table_name="founder_products")
    op.drop_table("founder_products")
