"""merge the founder migrations and the match facts one

Revision ID: b1e7c3a95d24
Revises: a9d4c2f17b30, c5f2a7d81e46
Create Date: 2026-12-28 22:00:00.000000

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "b1e7c3a95d24"
down_revision: str | Sequence[str] | None = ("a9d4c2f17b30", "c5f2a7d81e46")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
