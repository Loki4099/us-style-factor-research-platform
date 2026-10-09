"""Purpose-independent asset data heads and membership reconciliation records."""

from alembic import op

revision = "20260930_023_asset_dimensions"
down_revision = "20260930_022_holding_states"
branch_labels = None
depends_on = None


def upgrade():
    if (
        op.get_bind().exec_driver_sql("SELECT current_database()").scalar()
        != "style_rotation_v030_candidate"
    ):
        raise ValueError("unified_asset_migration_requires_candidate")
    op.execute("""
CREATE TABLE data.asset_dimension_head (
 listing_sid uuid NOT NULL REFERENCES catalog.listing(listing_sid),
 dimension_key text NOT NULL CHECK (length(btrim(dimension_key))>0),
 dataset_revision_id uuid NOT NULL REFERENCES data.dataset_revision(dataset_revision_id),
 generation bigint NOT NULL CHECK (generation>0),
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(listing_sid,dimension_key)
);
CREATE TABLE data.membership_reconciliation (
 reconciliation_id uuid PRIMARY KEY,
 left_revision_id uuid NOT NULL REFERENCES data.membership_revision(membership_revision_id),
 right_revision_id uuid NOT NULL REFERENCES data.membership_revision(membership_revision_id),
 coverage_start date NOT NULL,
 coverage_end date NOT NULL CHECK (coverage_end>=coverage_start),
 result text NOT NULL CHECK(result IN ('matched','conflict')),
 evidence jsonb NOT NULL,
 checked_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(left_revision_id,right_revision_id,coverage_start,coverage_end)
);
CREATE TABLE data.universe_membership_head (
 universe_definition_id uuid PRIMARY KEY
 REFERENCES catalog.universe_definition(universe_definition_id),
 membership_revision_id uuid NOT NULL REFERENCES data.membership_revision(membership_revision_id),
 reconciliation_id uuid NOT NULL REFERENCES data.membership_reconciliation(reconciliation_id),
 generation bigint NOT NULL CHECK(generation>0),
 updated_at timestamptz NOT NULL DEFAULT now()
);
""")


def downgrade():
    raise RuntimeError("Unified input references must be retained; use a verified restore")
