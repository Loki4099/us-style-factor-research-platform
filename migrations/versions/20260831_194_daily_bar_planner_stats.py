"""Make append-only Dataset cardinality visible to bounded market readers.

Revision ID: 20260831_194_daily_bar_stats
Revises: 20260830_193_artifact_purge
"""

from alembic import op

revision = "20260831_194_daily_bar_stats"
down_revision = "20260830_193_artifact_purge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE data.daily_bar ALTER COLUMN dataset_publication_id "
        "SET STATISTICS 1000"
    )
    op.execute(
        "CREATE STATISTICS data.v023_daily_bar_dataset_asset_session_stats "
        "(dependencies, ndistinct) ON dataset_publication_id,asset_id,session_date "
        "FROM data.daily_bar"
    )
    op.execute(
        "ANALYZE data.daily_bar (dataset_publication_id,asset_id,session_date)"
    )


def downgrade() -> None:
    op.execute(
        "DROP STATISTICS IF EXISTS data.v023_daily_bar_dataset_asset_session_stats"
    )
    op.execute(
        "ALTER TABLE data.daily_bar ALTER COLUMN dataset_publication_id "
        "SET STATISTICS -1"
    )
