"""add industry explore tables and saved items

Our copy of the industries inroad-sourcing publishes (public data, no
user_id), and saved_items, which belongs to the user.

Revision ID: b5d8e2f4a1c7
Revises: 9c4e2a7b1f53
Create Date: 2026-12-18 13:04:28.762949

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b5d8e2f4a1c7"
down_revision: str | Sequence[str] | None = "9c4e2a7b1f53"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "industries",
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("blurb", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("sub_industries", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("counts", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("people", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("communities", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("problems_shown_first", sa.Integer(), nullable=False),
        sa.Column("missing", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("notes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "copied_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("slug"),
    )
    op.create_table(
        "explore_primers",
        sa.Column("industry_slug", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("audience", sa.Text(), nullable=False),
        sa.Column("written_on", sa.Date(), nullable=True),
        sa.Column("sections", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("sources", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("courses", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint("status in ('ready', 'not_ready')", name="explore_primers_status_check"),
        sa.ForeignKeyConstraint(["industry_slug"], ["industries.slug"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("industry_slug"),
    )
    op.create_table(
        "industry_companies",
        sa.Column("industry_slug", sa.Text(), nullable=False),
        sa.Column("domain", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("sub_industry", sa.Text(), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("problem_slug", sa.Text(), nullable=True),
        sa.Column("approach", sa.Text(), nullable=True),
        sa.Column("one_line", sa.Text(), nullable=True),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("quote_url", sa.Text(), nullable=True),
        sa.Column("sources", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("role_words", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("software_roles_90d", sa.Integer(), nullable=False),
        sa.Column("funding_rounds_12m", sa.Integer(), nullable=False),
        sa.Column("hiring_posts_90d", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["industry_slug"], ["industries.slug"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("industry_slug", "domain"),
    )
    op.create_index("industry_companies_domain_idx", "industry_companies", ["domain"], unique=False)
    op.create_index(
        "industry_companies_problem_idx",
        "industry_companies",
        ["industry_slug", "problem_slug"],
        unique=False,
    )
    op.create_table(
        "industry_events",
        sa.Column("industry_slug", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("domain", sa.Text(), nullable=False),
        sa.Column("company_name", sa.Text(), nullable=False),
        sa.Column("happened_on", sa.Date(), nullable=False),
        sa.Column("proof", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("source_name", sa.Text(), nullable=False),
        sa.Column("found_on", sa.Date(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind in ('funding', 'hiring', 'launch', 'other')", name="industry_events_kind_check"
        ),
        sa.ForeignKeyConstraint(["industry_slug"], ["industries.slug"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("industry_slug", "key"),
    )
    op.create_index(
        "industry_events_feed_idx",
        "industry_events",
        ["industry_slug", "happened_on", "key"],
        unique=False,
    )
    op.create_table(
        "industry_problems",
        sa.Column("industry_slug", sa.Text(), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("approaches", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("domains", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("software_roles_90d", sa.Integer(), nullable=False),
        sa.Column("software_fit", sa.Text(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "kind in ('shared', 'other', 'unknown')", name="industry_problems_kind_check"
        ),
        sa.ForeignKeyConstraint(["industry_slug"], ["industries.slug"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("industry_slug", "slug"),
    )
    op.create_table(
        "saved_items",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("relation", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("href", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind in ('industry', 'problem', 'company', 'product', 'person', 'opening', 'primer', 'community')",
            name="saved_items_kind_check",
        ),
        sa.CheckConstraint(
            "relation = 'saved' or kind in ('person', 'community')",
            name="saved_items_follow_kind_check",
        ),
        sa.CheckConstraint("relation in ('saved', 'followed')", name="saved_items_relation_check"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "kind", "key", "relation", name="saved_items_user_item_key"),
    )
    op.create_index(
        "saved_items_user_created_idx", "saved_items", ["user_id", "created_at"], unique=False
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("saved_items_user_created_idx", table_name="saved_items")
    op.drop_table("saved_items")
    op.drop_table("industry_problems")
    op.drop_index("industry_events_feed_idx", table_name="industry_events")
    op.drop_table("industry_events")
    op.drop_index("industry_companies_problem_idx", table_name="industry_companies")
    op.drop_index("industry_companies_domain_idx", table_name="industry_companies")
    op.drop_table("industry_companies")
    op.drop_table("explore_primers")
    op.drop_table("industries")
