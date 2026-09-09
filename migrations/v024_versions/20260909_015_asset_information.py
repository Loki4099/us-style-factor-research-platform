"""Add non-operational research information for Assets.

Revision ID: 20260909_015_asset_information
Revises: 20260908_014_lifecycle_alias
"""

from __future__ import annotations

from alembic import op

from style_rotation.persistence.v024_schema import V024_METADATA

revision = "20260909_015_asset_information"
down_revision = "20260908_014_lifecycle_alias"
branch_labels = None
depends_on = None


def upgrade() -> None:
    V024_METADATA.create_all(
        op.get_bind(),
        tables=[V024_METADATA.tables["catalog.asset_information"]],
        checkfirst=False,
    )


def downgrade() -> None:
    V024_METADATA.tables["catalog.asset_information"].drop(
        op.get_bind(),
        checkfirst=True,
    )
