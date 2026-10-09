"""Immutable per-listing ancestry for rolling source windows; no copied price data."""

from alembic import op

revision = "20260930_026_asset_history"
down_revision = "20260930_025_product_scope"
branch_labels = None
depends_on = None


def upgrade():
    if (
        op.get_bind().exec_driver_sql("SELECT current_database()").scalar()
        != "style_rotation_v030_candidate"
    ):
        raise ValueError("asset_history_requires_candidate")
    op.execute("""
CREATE TABLE data.asset_history_link (
 listing_sid uuid NOT NULL REFERENCES catalog.listing(listing_sid),
 dimension_key text NOT NULL,
 dataset_revision_id uuid NOT NULL REFERENCES data.dataset_revision(dataset_revision_id),
 parent_dataset_revision_id uuid,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(listing_sid,dimension_key,dataset_revision_id),
 FOREIGN KEY(listing_sid,dimension_key,parent_dataset_revision_id)
 REFERENCES data.asset_history_link(listing_sid,dimension_key,dataset_revision_id),
 CHECK(parent_dataset_revision_id IS NULL OR parent_dataset_revision_id<>dataset_revision_id)
);
INSERT INTO data.asset_history_link(listing_sid,dimension_key,dataset_revision_id)
SELECT listing_sid,dimension_key,dataset_revision_id FROM data.asset_dimension_head;
COMMENT ON TABLE data.asset_history_link IS
 'Immutable asset-specific input ancestry. '
 'Rolling source windows retain prior history by reference.';
""")


def downgrade():
    raise RuntimeError("Preserve pinned asset histories; restore verified baseline")
