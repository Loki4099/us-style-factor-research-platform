"""Unified per-asset facts and independent raw lake; additive candidate migration."""

from pathlib import Path

from alembic import op

revision = "20260929_018_unified_lake"
down_revision = "20260909_017_release_freeze"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8-sig")
    op.get_bind().exec_driver_sql(sql)
    # Empty responses are evidence too; only the candidate schema relaxes this.
    op.execute(
        "ALTER TABLE data.source_snapshot DROP CONSTRAINT ck_source_snapshot_byte_count_positive"
    )
    op.execute(
        "ALTER TABLE data.source_snapshot ADD CONSTRAINT "
        "ck_source_snapshot_byte_count_nonnegative CHECK (byte_count >= 0)"
    )


def downgrade() -> None:
    raise RuntimeError(
        "Evidence-preserving migration: roll back by switching to the retained v0.26 database"
    )
