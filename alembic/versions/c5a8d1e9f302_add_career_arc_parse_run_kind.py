"""career_arc_parse pipeline runs: the kind a long document read runs under.

Revision ID: c5a8d1e9f302
Revises: a4d9e2c7f1b3
"""

from typing import Sequence, Union

from alembic import op

revision: str = "c5a8d1e9f302"
down_revision: Union[str, Sequence[str], None] = "a4d9e2c7f1b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint("pipeline_runs_kind_check", "pipeline_runs", type_="check")
    op.create_check_constraint(
        "pipeline_runs_kind_check",
        "pipeline_runs",
        "kind in ('company_match', 'outreach_draft', 'career_arc_parse')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM pipeline_runs WHERE kind = 'career_arc_parse'")
    op.drop_constraint("pipeline_runs_kind_check", "pipeline_runs", type_="check")
    op.create_check_constraint(
        "pipeline_runs_kind_check",
        "pipeline_runs",
        "kind in ('company_match', 'outreach_draft')",
    )
