"""add fit score to companies

How well a matched company's open role fits the person (0 to 100), the short
reasons behind it, how the company was verified, and where it was found.
All nullable: companies added by domain have none of them.

Revision ID: d8b3f5a21c69
Revises: c7e2a9f4d015
Create Date: 2026-12-08 10:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d8b3f5a21c69"
down_revision: Union[str, Sequence[str], None] = "c7e2a9f4d015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("companies", sa.Column("fit_score", sa.Integer(), nullable=True))
    op.add_column(
        "companies", sa.Column("fit_reasons", postgresql.ARRAY(sa.Text()), nullable=True)
    )
    op.add_column("companies", sa.Column("verified_via", sa.String(40), nullable=True))
    op.add_column("companies", sa.Column("match_source", sa.String(40), nullable=True))
    op.create_check_constraint(
        "companies_fit_score_range",
        "companies",
        "fit_score IS NULL OR (fit_score >= 0 AND fit_score <= 100)",
    )


def downgrade() -> None:
    op.drop_constraint("companies_fit_score_range", "companies", type_="check")
    op.drop_column("companies", "match_source")
    op.drop_column("companies", "verified_via")
    op.drop_column("companies", "fit_reasons")
    op.drop_column("companies", "fit_score")
