"""Allow the ordered 256-input v0.23 model Feature Schema projection.

Revision ID: 20260825_154_v023_schema_v2
Revises: 20260825_153_v023_agg_v2_doc
"""

from alembic import op

revision = "20260825_154_v023_schema_v2"
down_revision = "20260825_153_v023_agg_v2_doc"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE aggregation.v022_feature_schema_version
          DROP CONSTRAINT v022_feature_schema_version_input_count_check,
          ADD CONSTRAINT ck_v022_feature_schema_version_input_count CHECK (
            (version_number=1 AND input_count BETWEEN 1 AND 32)
            OR (version_number=2 AND input_count BETWEEN 1 AND 256)
          );
        """
    )


def downgrade() -> None:
    raise RuntimeError(
        "v0.23 Feature Schema v2 identities are append-only and cannot be downgraded"
    )
