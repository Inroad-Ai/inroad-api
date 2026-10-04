"""Keep one saved research run per user and company.

Revision ID: 7c4a91e2d865
Revises: 6a9c3d7e2f10
"""

from alembic import op

revision = "7c4a91e2d865"
down_revision = "6a9c3d7e2f10"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DELETE FROM research_runs
        WHERE id IN (
            SELECT id FROM (
                SELECT id, row_number() OVER (
                    PARTITION BY user_id, company_id
                    ORDER BY created_at DESC, id DESC
                ) AS row_number
                FROM research_runs
            ) ranked
            WHERE row_number > 1
        )
        """
    )
    op.create_unique_constraint(
        "research_runs_user_company_key", "research_runs", ["user_id", "company_id"]
    )


def downgrade() -> None:
    op.drop_constraint("research_runs_user_company_key", "research_runs", type_="unique")
