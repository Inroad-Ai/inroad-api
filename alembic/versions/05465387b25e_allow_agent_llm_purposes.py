"""allow agent llm purposes

Revision ID: 05465387b25e
Revises: c54a61186187
Create Date: 2026-12-14 23:34:24.366238

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "05465387b25e"
down_revision: Union[str, Sequence[str], None] = "c54a61186187"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_NEW = "purpose IN ('outreach_draft', 'agent_concierge', 'agent_planner', 'agent_writer', 'agent_reader')"
_OLD = "purpose IN ('outreach_draft')"


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_constraint("llm_assignments_purpose_check", "llm_assignments", type_="check")
    op.create_check_constraint("llm_assignments_purpose_check", "llm_assignments", _NEW)


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DELETE FROM llm_assignments WHERE purpose LIKE 'agent_%'")
    op.drop_constraint("llm_assignments_purpose_check", "llm_assignments", type_="check")
    op.create_check_constraint("llm_assignments_purpose_check", "llm_assignments", _OLD)
