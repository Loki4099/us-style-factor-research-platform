"""Immutable evidence for offline catalog corrections; ordinary catalog updates stay forbidden."""

from alembic import op

revision = "20261006_037_catalog_audit"
down_revision = "20261006_036_listing_identity"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE catalog.offline_correction_audit (
      correction_id text PRIMARY KEY CHECK(length(correction_id)=64),
      listing_sid uuid NOT NULL REFERENCES catalog.listing(listing_sid),
      before_document jsonb NOT NULL, after_document jsonb NOT NULL,
      source_snapshot_id uuid NOT NULL REFERENCES data.source_snapshot(snapshot_id),
      reason text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now()
    )""")
    op.execute("""CREATE TRIGGER immutable_catalog_correction BEFORE UPDATE OR DELETE
      ON catalog.offline_correction_audit FOR EACH ROW EXECUTE FUNCTION ops.reject_immutable_mutation()""")


def downgrade():
    raise RuntimeError("Catalog correction requires its verified migration backup")
