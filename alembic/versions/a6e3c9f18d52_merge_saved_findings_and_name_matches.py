"""merge the saved research findings and the profile name matches

Revision ID: a6e3c9f18d52
Revises: b8d3f5a17c42, c4f1a8e6d2b9
Create Date: 2026-12-31 15:30:00.000000

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "a6e3c9f18d52"
down_revision: str | Sequence[str] | None = ("b8d3f5a17c42", "c4f1a8e6d2b9")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
