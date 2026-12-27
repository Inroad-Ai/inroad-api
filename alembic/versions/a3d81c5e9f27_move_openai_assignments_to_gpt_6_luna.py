"""move openai assignments to gpt-6-luna

gpt-4o and gpt-4.1 shut down in the OpenAI API on 14 January 2027. Saved
user choices move to gpt-6-luna, the only OpenAI model InRoad now runs.

Revision ID: a3d81c5e9f27
Revises: 7c2e9a4f1d38
Create Date: 2026-12-27 19:10:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a3d81c5e9f27"
down_revision: Union[str, Sequence[str], None] = "7c2e9a4f1d38"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE llm_assignments SET model = 'gpt-6-luna', updated_at = now() "
            "WHERE provider = 'openai' AND model <> 'gpt-6-luna'"
        )
    )


def downgrade() -> None:
    # The old models no longer exist, so there is nothing to go back to.
    pass
