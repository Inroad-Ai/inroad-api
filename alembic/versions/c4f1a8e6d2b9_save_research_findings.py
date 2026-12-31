"""save research findings

A finding is saved with the web page it was read on, since it has no page of
its own in the app.

Revision ID: c4f1a8e6d2b9
Revises: e7a2c9d4b6f1
Create Date: 2026-12-29 01:20:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4f1a8e6d2b9"
down_revision: str | Sequence[str] | None = "e7a2c9d4b6f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = (
    "kind in ('industry', 'problem', 'company', 'product', 'person', 'opening', 'primer', "
    "'community')"
)
_NEW = _OLD.replace("'community')", "'community', 'finding')")


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("saved_items", sa.Column("source_url", sa.Text(), nullable=True))
    op.drop_constraint("saved_items_kind_check", "saved_items", type_="check")
    op.create_check_constraint("saved_items_kind_check", "saved_items", _NEW)


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("delete from saved_items where kind = 'finding'")
    op.drop_constraint("saved_items_kind_check", "saved_items", type_="check")
    op.create_check_constraint("saved_items_kind_check", "saved_items", _OLD)
    op.drop_column("saved_items", "source_url")
