"""merge the founder search limits and the profile lookups

Revision ID: d8b3f61c4a27
Revises: a4d7e92c6b18, c5a9e2f41b88
Create Date: 2026-12-28 22:00:00.000000

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "d8b3f61c4a27"
down_revision: str | Sequence[str] | None = ("a4d7e92c6b18", "c5a9e2f41b88")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
