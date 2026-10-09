"""Admit independent automatic membership evidence monitoring tasks."""

from alembic import op

revision = "20261001_030_membership_task"
down_revision = "20260930_029_asset_status"
branch_labels = None
depends_on = None


def upgrade():
    if (
        op.get_bind().exec_driver_sql("SELECT current_database()").scalar()
        != "style_rotation_v030_candidate"
    ):
        raise ValueError("membership_task_requires_candidate")
    op.execute("ALTER TABLE ops.pipeline_task DROP CONSTRAINT pipeline_task_kind_check")
    op.execute("""ALTER TABLE ops.pipeline_task ADD CONSTRAINT pipeline_task_kind_check
        CHECK(kind IN ('refresh','research','recommend','backtest','membership'))""")


def downgrade():
    raise RuntimeError("Retain membership evidence tasks; restore the preserved candidate baseline")
