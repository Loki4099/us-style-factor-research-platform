"""Explicit computation blockers, superseded work and queue timing."""

from alembic import op

revision = "20261004_033_task_policy"
down_revision = "20261002_032_product_validity"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE ops.pipeline_task DROP CONSTRAINT pipeline_task_state_check")
    op.execute("""ALTER TABLE ops.pipeline_task ADD CONSTRAINT pipeline_task_state_check
        CHECK (state IN ('pending','running','retry','completed','blocked','superseded'))""")
    op.execute(
        "ALTER TABLE ops.pipeline_task ADD COLUMN queued_at timestamptz NOT NULL DEFAULT now()"
    )
    op.execute("CREATE INDEX pipeline_task_subject ON ops.pipeline_task(kind,subject,state)")


def downgrade():
    raise RuntimeError("Preserve task history; restore a matching database backup for rollback")
