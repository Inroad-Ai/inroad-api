"""merge founder contacts and profile specialties heads

Revision ID: e5a2c7b91d04
Revises: b71e0c4d9a2f, b7d4f1a9c3e2
Create Date: 2026-12-20 17:00:00.000000

"""

from collections.abc import Sequence

revision: str = "e5a2c7b91d04"
down_revision: str | Sequence[str] | None = ("b71e0c4d9a2f", "b7d4f1a9c3e2")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Nothing to change: this only joins the two heads."""


def downgrade() -> None:
    """Nothing to change: this only splits the two heads again."""
