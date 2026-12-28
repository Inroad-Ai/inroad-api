"""merge explore facts and staging heads

Revision ID: 0dd9c2130ca1
Revises: c5f2a7d81e46, e7a2c9d4b6f1
Create Date: 2026-12-28 16:32:53.572254

"""

from collections.abc import Sequence

revision: str = "0dd9c2130ca1"
down_revision: str | Sequence[str] | None = ("c5f2a7d81e46", "e7a2c9d4b6f1")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Nothing to change: this only joins the two heads."""


def downgrade() -> None:
    """Nothing to change: this only splits the two heads again."""
