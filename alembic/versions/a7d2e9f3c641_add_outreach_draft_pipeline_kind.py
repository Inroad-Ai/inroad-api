"""allow outreach_draft as a pipeline_runs kind

Revision ID: a7d2e9f3c641
Revises: b4f1a2c7d9e0
Create Date: 2026-10-27 04:30:00.000000

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a7d2e9f3c641'
down_revision: Union[str, Sequence[str], None] = 'b4f1a2c7d9e0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint('pipeline_runs_kind_check', 'pipeline_runs', type_='check')
    op.create_check_constraint(
        'pipeline_runs_kind_check',
        'pipeline_runs',
        "kind in ('company_match', 'outreach_draft')",
    )


def downgrade() -> None:
    op.drop_constraint('pipeline_runs_kind_check', 'pipeline_runs', type_='check')
    op.create_check_constraint(
        'pipeline_runs_kind_check',
        'pipeline_runs',
        "kind in ('company_match')",
    )
