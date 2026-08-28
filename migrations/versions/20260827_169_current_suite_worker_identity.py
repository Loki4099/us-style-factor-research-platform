"""Allow the current runtime identity in Suite planning evidence.

Revision ID: 20260827_169_current_worker
Revises: 20260827_168_current_intent
"""

from alembic import op

revision = "20260827_169_current_worker"
down_revision = "20260827_168_current_intent"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE experiment.v023_suite_runtime_planning_failure
          ALTER COLUMN worker_key TYPE text
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE experiment.v023_suite_runtime_planning_failure
          ALTER COLUMN worker_key TYPE varchar(160)
        """
    )
