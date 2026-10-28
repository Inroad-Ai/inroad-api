"""outreach_draft pipeline runs: the kind, the run's params, its error code

`params` names what a run is for (an outreach run's person and sequence
position), so a repeated click reuses the active run and a poll can check
the run belongs to the person it asks about. `error_code` sits beside the
user-facing `error` message so a caller can branch without parsing text.

Revision ID: a7d2e9f3c641
Revises: b4f1a2c7d9e0
Create Date: 2026-10-27 04:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'a7d2e9f3c641'
down_revision: Union[str, Sequence[str], None] = 'b4f1a2c7d9e0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('pipeline_runs', sa.Column('params', postgresql.JSONB(), nullable=True))
    op.add_column('pipeline_runs', sa.Column('error_code', sa.Text(), nullable=True))
    op.drop_constraint('pipeline_runs_kind_check', 'pipeline_runs', type_='check')
    op.create_check_constraint(
        'pipeline_runs_kind_check',
        'pipeline_runs',
        "kind in ('company_match', 'outreach_draft')",
    )


def downgrade() -> None:
    # The narrower CHECK can't be restored while outreach runs exist.
    op.execute("DELETE FROM pipeline_runs WHERE kind = 'outreach_draft'")
    op.drop_constraint('pipeline_runs_kind_check', 'pipeline_runs', type_='check')
    op.create_check_constraint(
        'pipeline_runs_kind_check',
        'pipeline_runs',
        "kind in ('company_match')",
    )
    op.drop_column('pipeline_runs', 'error_code')
    op.drop_column('pipeline_runs', 'params')
