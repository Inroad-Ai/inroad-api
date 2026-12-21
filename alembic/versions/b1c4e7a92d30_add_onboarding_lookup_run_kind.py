"""onboarding_lookup pipeline runs: the signup lookup of public data.

Revision ID: b1c4e7a92d30
Revises: d8b3f5a21c69
"""

from typing import Sequence, Union

from alembic import op

revision: str = "b1c4e7a92d30"
down_revision: Union[str, Sequence[str], None] = "d8b3f5a21c69"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint("pipeline_runs_kind_check", "pipeline_runs", type_="check")
    op.create_check_constraint(
        "pipeline_runs_kind_check",
        "pipeline_runs",
        "kind in ('company_match', 'outreach_draft', 'career_arc_parse', 'onboarding_lookup')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM pipeline_runs WHERE kind = 'onboarding_lookup'")
    op.drop_constraint("pipeline_runs_kind_check", "pipeline_runs", type_="check")
    op.create_check_constraint(
        "pipeline_runs_kind_check",
        "pipeline_runs",
        "kind in ('company_match', 'outreach_draft', 'career_arc_parse')",
    )
