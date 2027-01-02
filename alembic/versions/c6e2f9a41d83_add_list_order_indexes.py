"""indexes for the order the company and people lists are read in

Built concurrently, so a deploy never blocks writes. A build that was cut short
leaves an invalid index behind, which is dropped before the next try.

Revision ID: c6e2f9a41d83
Revises: ad31c0f5e7b2
Create Date: 2027-01-02 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "c6e2f9a41d83"
down_revision: str | Sequence[str] | None = "ad31c0f5e7b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OTHER_CITY = "(CASE WHEN match_facts ->> 'other_city' = 'true' THEN 1 ELSE 0 END)"
_INDEXES = {
    "companies_user_goal_updated_idx": "companies (user_id, goal_id, updated_at DESC, domain)",
    "companies_user_goal_stage_updated_idx": (
        "companies (user_id, goal_id, stage, updated_at DESC)"
    ),
    "companies_user_goal_fit_idx": (
        f"companies (user_id, goal_id, {_OTHER_CITY}, fit_score DESC NULLS LAST, domain)"
    ),
    "people_user_goal_updated_idx": "people (user_id, goal_id, updated_at DESC)",
    "people_user_goal_stage_updated_idx": "people (user_id, goal_id, stage, updated_at DESC)",
}


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, definition in _INDEXES.items():
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            op.execute(f"CREATE INDEX CONCURRENTLY {name} ON {definition}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in reversed(_INDEXES):
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
