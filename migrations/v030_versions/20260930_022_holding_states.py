"""Allow explicitly documented post-membership holding valuation in candidate only."""

from alembic import op

revision = "20260930_022_holding_states"
down_revision = "20260930_021_membership_events"
branch_labels = None
depends_on = None


def upgrade():
    if (
        op.get_bind().exec_driver_sql("SELECT current_database()").scalar()
        != "style_rotation_v030_candidate"
    ):
        raise ValueError("holding_state_migration_requires_candidate")
    op.execute("""
ALTER TABLE data.research_asset_state_interval
 DROP CONSTRAINT ck_research_asset_state_interval_usable_data_requires_member;
ALTER TABLE data.research_asset_state_interval
 ADD CONSTRAINT ck_research_asset_state_interval_usable_data_requires_member
 CHECK (NOT has_usable_market_data OR is_member OR
        reason_codes @> '["historical_member_exit_holding_only"]'::jsonb);
""")


def downgrade():
    raise RuntimeError("Preserve admitted holding states; restore a verified baseline to roll back")
