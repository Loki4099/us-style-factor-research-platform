"""Move configuration readiness out of the v0.24 Asset layer.

Revision ID: 20260907_004_asset_state
Revises: 20260904_003_wp42_factor_series
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20260907_004_asset_state"
down_revision = "20260904_003_wp42_factor_series"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The v0.24 root migration intentionally builds the current frozen
    # metadata on a fresh database.  Therefore a clean install already has the
    # corrected object and this compatibility migration is only needed for an
    # existing database that reached revision 003 under the earlier contract.
    if sa.inspect(op.get_bind()).has_table(
        "research_asset_state_interval", schema="data"
    ):
        return
    op.execute(
        "ALTER TABLE data.research_eligibility_interval "
        "RENAME TO research_asset_state_interval"
    )
    op.execute(
        "ALTER TABLE data.research_asset_state_interval "
        "RENAME COLUMN is_warmup_ready TO has_usable_market_data"
    )
    op.execute(
        "ALTER TABLE data.asset_pool_release "
        "RENAME COLUMN eligibility_revision_id TO profile_state_revision_id"
    )
    op.execute(
        "ALTER TABLE data.asset_pool_release "
        "RENAME CONSTRAINT ck_asset_pool_release_eligibility_identity "
        "TO ck_asset_pool_release_profile_state_identity"
    )
    op.execute(
        "ALTER TABLE data.research_asset_state_interval "
        "DROP CONSTRAINT ck_research_eligibility_interval_selectable_prerequisites"
    )
    op.execute("ALTER TABLE data.research_asset_state_interval DROP COLUMN is_selectable")
    op.execute(
        "ALTER TABLE data.research_asset_state_interval "
        "ADD CONSTRAINT ck_research_asset_state_interval_usable_data_requires_member "
        "CHECK (NOT has_usable_market_data OR is_member)"
    )
    op.execute(
        "ALTER TABLE data.research_asset_state_interval "
        "RENAME CONSTRAINT ex_research_eligibility_interval_no_overlap "
        "TO ex_research_asset_state_interval_no_overlap"
    )
    for old_name, new_name in (
        ("pk_research_eligibility_interval", "pk_research_asset_state_interval"),
        (
            "fk_research_eligibility_interval_asset_pool_revision_id_ce55",
            "fk_research_asset_state_interval_asset_pool_revision_id_6b94",
        ),
        (
            "fk_research_eligibility_interval_quality_gate_id_qualit_6021",
            "fk_research_asset_state_interval_quality_gate_id_qualit_6415",
        ),
        (
            "fk_research_eligibility_interval_security_sid_security",
            "fk_research_asset_state_interval_security_sid_security",
        ),
        (
            "fk_research_eligibility_interval_listing_sid_listing",
            "fk_research_asset_state_interval_listing_sid_listing",
        ),
        (
            "ck_research_eligibility_interval_effective_interval",
            "ck_research_asset_state_interval_effective_interval",
        ),
    ):
        op.execute(
            "ALTER TABLE data.research_asset_state_interval "
            f"RENAME CONSTRAINT {old_name} TO {new_name}"
        )
    op.execute(
        "ALTER TRIGGER trg_research_eligibility_interval_immutable "
        "ON data.research_asset_state_interval "
        "RENAME TO trg_research_asset_state_interval_immutable"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TRIGGER trg_research_asset_state_interval_immutable "
        "ON data.research_asset_state_interval "
        "RENAME TO trg_research_eligibility_interval_immutable"
    )
    for old_name, new_name in (
        (
            "ck_research_asset_state_interval_effective_interval",
            "ck_research_eligibility_interval_effective_interval",
        ),
        (
            "fk_research_asset_state_interval_listing_sid_listing",
            "fk_research_eligibility_interval_listing_sid_listing",
        ),
        (
            "fk_research_asset_state_interval_security_sid_security",
            "fk_research_eligibility_interval_security_sid_security",
        ),
        (
            "fk_research_asset_state_interval_quality_gate_id_qualit_6415",
            "fk_research_eligibility_interval_quality_gate_id_qualit_6021",
        ),
        (
            "fk_research_asset_state_interval_asset_pool_revision_id_6b94",
            "fk_research_eligibility_interval_asset_pool_revision_id_ce55",
        ),
        ("pk_research_asset_state_interval", "pk_research_eligibility_interval"),
    ):
        op.execute(
            "ALTER TABLE data.research_asset_state_interval "
            f"RENAME CONSTRAINT {old_name} TO {new_name}"
        )
    op.execute(
        "ALTER TABLE data.research_asset_state_interval "
        "RENAME CONSTRAINT ex_research_asset_state_interval_no_overlap "
        "TO ex_research_eligibility_interval_no_overlap"
    )
    op.execute(
        "ALTER TABLE data.research_asset_state_interval "
        "DROP CONSTRAINT ck_research_asset_state_interval_usable_data_requires_member"
    )
    op.execute(
        "ALTER TABLE data.research_asset_state_interval "
        "ADD COLUMN is_selectable boolean NOT NULL DEFAULT true"
    )
    op.execute(
        "ALTER TABLE data.research_asset_state_interval "
        "RENAME COLUMN has_usable_market_data TO is_warmup_ready"
    )
    op.execute(
        "ALTER TABLE data.asset_pool_release "
        "RENAME CONSTRAINT ck_asset_pool_release_profile_state_identity "
        "TO ck_asset_pool_release_eligibility_identity"
    )
    op.execute(
        "ALTER TABLE data.asset_pool_release "
        "RENAME COLUMN profile_state_revision_id TO eligibility_revision_id"
    )
    op.execute(
        "ALTER TABLE data.research_asset_state_interval "
        "ADD CONSTRAINT ck_research_eligibility_interval_selectable_prerequisites "
        "CHECK (NOT is_selectable OR (is_member AND is_warmup_ready AND is_tradable))"
    )
    op.execute(
        "ALTER TABLE data.research_asset_state_interval "
        "RENAME TO research_eligibility_interval"
    )
